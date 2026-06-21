"""E-051 position headline translator — turn a bare YES/NO contract side into
the concrete real-world ACTION Ivan places.

Binding rule: EdgeFinder Rules §3 / error catalog E-051 / mistake M-015 /
Issue 2026-06-14-03. Every pick on the Bet Ledger surfaces must LEAD with the
position Ivan actually places — "Back the Texas Rangers (to beat Boston)",
"Bet UNDER 8.5 total runs", "Bet BTC BELOW $66,250" — never a bare "Side: NO".

The complaint that triggered this: "when you say YES for Texas vs Boston
winner, who am I betting to win? Give me under/over instead of yes/no." The
durable fix is to make the LEDGER RENDER itself emit the translated headline so
the orchestrator stops hand-writing it every run.

SAFETY INVARIANT (highest priority): a WRONG headline is far worse than NO
headline — Ivan places real money off it. ``position_headline`` is a PURE,
TOTAL, side-effect-free function. It emits a headline ONLY when it can
confidently determine type + direction + number/team; otherwise it returns
``None`` and the caller falls back to the EXISTING display (bold title +
"Side: NO" line) unchanged. It NEVER guesses direction and NEVER raises.

Data constraints (verified against the live DB):
- ``bet['market_type']`` is ALWAYS the literal string "binary" — it does NOT
  tell game vs O/U vs threshold vs bin. Classification keys off the TICKER
  (``bet['event_id']``) pattern + the title text ONLY. Never branch on
  market_type.
- ``yes_sub_title`` is NOT stored. The only direction signal is the enriched
  ``bet['title']`` (carries the comparator / "— NO = Under" / "(win if …)"
  clause) combined with ``bet['side']``.
"""

from __future__ import annotations

import re
from typing import Any, Optional

__all__ = ["position_headline"]


# ── normalization helpers ─────────────────────────────────────────────────────

def _strip(title: str) -> str:
    """Drop Obsidian bold markers, collapse whitespace. Keep em-dashes and
    unicode comparators (≤ ≥) intact — they carry direction."""
    t = (title or "").replace("**", "")
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def _side(bet: dict[str, Any]) -> Optional[str]:
    s = (bet.get("side") or "").strip().lower()
    return s if s in ("yes", "no") else None


def _fmt_num(n: str) -> str:
    """Render a numeric string without a trailing .0 when whole."""
    try:
        f = float(n)
    except (TypeError, ValueError):
        return n
    if f == int(f):
        return str(int(f))
    return n.rstrip("0").rstrip(".") if "." in n else n


# Anchored detectors keyed off ticker + title.
_RE_GAME_TICKER = re.compile(r"^KX[A-Z]*GAME-.+-(?P<tail>[A-Z0-9]{2,4})$")
_RE_GAME_TITLE = re.compile(
    r"^(?P<a>.+?)\s+vs\.?\s+(?P<b>.+?)\s+Winner\?$", re.IGNORECASE
)
_RE_GAME_DATEHEAD = re.compile(r"^[0-9]{2}[A-Z]{3}[0-9]+")

_RE_OU_TAG = re.compile(
    r"O/U\s*(?P<num>\d+(?:\.\d+)?)\s*[—-]\s*(?P<tagside>YES|NO)\s*=\s*"
    r"(?P<dir>Over|Under)\b",
    re.IGNORECASE,
)
# Polymarket O/U enrichment that embeds the number in the outcome label and has
# NO literal "O/U" token, e.g. "— YES = Under 44.5", "— NO = Over 8.5",
# "— YES = Under 2.5 goals". Direction + number live together in the tag.
_RE_OU_PM_TAG = re.compile(
    r"[—-]\s*(?P<tagside>YES|NO)\s*=\s*(?P<dir>Over|Under)\s*"
    r"(?P<num>\d+(?:\.\d+)?)\s*(?P<unit>[a-z]+)?\s*$",
    re.IGNORECASE,
)
_RE_OU_TICKER = re.compile(r"-total-(?P<tnum>\d+)pt(?P<tdec>\d+)")

_RE_TWX_TICKER = re.compile(
    r"^KXHIGH[A-Z]+-\d{2}[A-Z]{3}\d{2}-T(?P<strike>\d+(?:\.\d+)?)$"
)
_RE_TWX_CITY = re.compile(r"high temp in\s+(?P<city>.+?)\s+be", re.IGNORECASE)
_RE_TWX_CMP = re.compile(r"be\s*(?P<op>[<>])\s*(?P<n>\d+(?:\.\d+)?)\s*°?")

_RE_BIN_TICKER = re.compile(
    r"^KXHIGH[A-Z]+-\d{2}[A-Z]{3}\d{2}-B(?P<bx>\d+(?:\.\d+)?)$"
)
_RE_BIN_RANGE = re.compile(r"be\s*(?P<lo>\d+)\s*[-–]\s*(?P<hi>\d+)\s*°?")

_RE_CRYPTO_TICKER = re.compile(
    r"^KX(?P<asset>BTC|ETH)D?-.*-T(?P<strike>\d+(?:\.\d+)?)$"
)

_RE_PM_TAG = re.compile(r"[—-]\s*(?P<tagside>YES|NO)\s*=\s*(?P<outcome>.+?)\s*$",
                        re.IGNORECASE)
_RE_PM_VS = re.compile(r"(?P<a>.+?)\s+vs\.?\s+(?P<b>.+?)\s*$", re.IGNORECASE)


# ── game-winner (Kalshi KX*GAME) ──────────────────────────────────────────────

def _code_to_name_score(code: str, name: str) -> int:
    """How strongly does a ticker team-CODE refer to the title team NAME?

    Higher = stronger. 0 = no signal. Pure heuristic over the conventions
    Kalshi/sports feeds use for short codes (prefix of the name, initials of
    the words, or an in-order subsequence). This is used to map the ticker
    tail to a TEAM by NAME — never by title position — so the YES/NO team is
    correct regardless of whether the enriched title names the teams in the
    same order the ticker concatenates their codes.
    """
    c = (code or "").lower()
    toks = re.findall(r"[a-z0-9]+", (name or "").lower())
    if not c or not toks:
        return 0
    joined = "".join(toks)
    score = 0
    # 1. code is a prefix of the concatenated name (TEX->texas, BOS->boston).
    if joined.startswith(c):
        score = max(score, 90 + len(c))
    # 2. code equals / leads the word initials (SF->san francisco, NYM->new
    #    york mets, AZ->arizona? no — handled by subsequence/first-word below).
    initials = "".join(t[0] for t in toks)
    if initials == c:
        score = max(score, 80 + len(c))
    if len(c) >= 2 and initials.startswith(c):
        score = max(score, 70 + len(c))
    # 3. each char of code appears in order across the joined name (AZ->arizona,
    #    WSH->washington, CHC->chicago(c)). Weakest signal — needs the
    #    assignment tie-break to disambiguate.
    it = iter(joined)
    if all(ch in it for ch in c):
        score = max(score, 30 + len(c))
    # 4. first-word two-char prefix (CHC->chicago, BOS->boston).
    if len(c) >= 2 and toks[0].startswith(c[:2]):
        score = max(score, 40)
    return score


def _try_game(bet: dict[str, Any], side: str) -> Optional[str]:
    event_id = (bet.get("event_id") or "")
    tm = _RE_GAME_TICKER.match(event_id.upper())
    if not tm:
        return None
    tail = tm.group("tail")

    title = _strip(bet.get("title") or "")
    title_m = _RE_GAME_TITLE.match(title)
    if not title_m:
        return None
    team_a = title_m.group("a").strip()
    team_b = title_m.group("b").strip()

    # Extract the concatenated team-code segment: strip the GAME prefix, the
    # final -<tail>, then a leading date/time block.
    body = re.sub(r"^KX[A-Z]*GAME-", "", event_id.upper())
    body = re.sub(r"-" + re.escape(tail) + r"$", "", body)
    codes = _RE_GAME_DATEHEAD.sub("", body)
    if not codes:
        return None

    # The body is the two team codes concatenated. The tail is one of them
    # (its prefix XOR suffix); the remaining substring is the OTHER team's
    # code. Require exactly one — both/neither -> ambiguous -> refuse.
    is_prefix = codes.startswith(tail)
    is_suffix = codes.endswith(tail)
    if is_prefix == is_suffix:
        return None
    other = codes[len(tail):] if is_prefix else codes[: len(codes) - len(tail)]
    if not other:
        return None

    # Resolve the YES team by NAME, not by title position. Score both
    # assignments of {tail, other} -> {team_a, team_b} and pick the one with
    # the higher total match. Kalshi concatenates codes in a fixed canonical
    # order that need NOT match the title's "A vs B" order; mapping by position
    # backs the WRONG team whenever the two orders disagree (E-051 stop-ship).
    # Assignment 1: tail->team_a (so YES team = team_a).
    # Assignment 2: tail->team_b (so YES team = team_b).
    asg_a = _code_to_name_score(tail, team_a) + _code_to_name_score(other, team_b)
    asg_b = _code_to_name_score(tail, team_b) + _code_to_name_score(other, team_a)
    if asg_a == asg_b:
        # Tie (incl. both-zero): cannot confidently name the YES team -> refuse
        # rather than guess. A missing headline beats a wrong one.
        return None
    yes_team, no_team = (team_a, team_b) if asg_a > asg_b else (team_b, team_a)

    if side == "yes":
        back, beat = yes_team, no_team
    else:
        back, beat = no_team, yes_team
    return f"Back {back} (to beat {beat})"


# ── over/under total (Kalshi + Polymarket O/U) ────────────────────────────────

def _ou_unit(event_id: str) -> str:
    e = (event_id or "").lower()
    if e.startswith("mlb"):
        return "total runs"
    if e.startswith("nba") or e.startswith("wnba"):
        return "total points"
    if e.startswith("nhl") or e.startswith("fif") or e.startswith("sud"):
        return "total goals"
    return "total"


def _try_ou(bet: dict[str, Any], side: str) -> Optional[str]:
    title = _strip(bet.get("title") or "")
    event_id = bet.get("event_id") or ""

    # Canonical Kalshi/feed shape: "O/U N — SIDE = Over/Under".
    m = _RE_OU_TAG.search(title)
    pm_unit = None
    if m:
        num = m.group("num")
        tagside = m.group("tagside").lower()
        direction = m.group("dir").capitalize()  # "Over" / "Under"
        # Ticker cross-check: -total-Npt M must agree with the title num.
        tm = _RE_OU_TICKER.search(event_id)
        if tm:
            tnum = f"{tm.group('tnum')}.{tm.group('tdec')}"
            if float(tnum) != float(num):
                return None
    else:
        # Polymarket shape with the number embedded in the outcome label and
        # NO "O/U" token, e.g. "— YES = Under 44.5", "— NO = Over 8.5 goals".
        pm = _RE_OU_PM_TAG.search(title)
        if not pm:
            return None
        num = pm.group("num")
        tagside = pm.group("tagside").lower()
        direction = pm.group("dir").capitalize()
        pm_unit = (pm.group("unit") or "").strip().lower() or None

    # Direction contradiction guard: the tag documents tagside; it MUST equal
    # bets.side or refuse (never silently reconcile a possibly-malformed tag).
    if tagside != side:
        return None

    verb = "OVER" if direction == "Over" else "UNDER"
    if pm_unit:
        # Trust the unit named in the label (e.g. "goals", "runs", "points").
        return f"Bet {verb} {_fmt_num(num)} total {pm_unit}"
    unit = _ou_unit(event_id)
    return f"Bet {verb} {_fmt_num(num)} {unit}"


# ── threshold weather (Kalshi KXHIGH*-T*) ─────────────────────────────────────

def _try_threshold_weather(bet: dict[str, Any], side: str) -> Optional[str]:
    event_id = bet.get("event_id") or ""
    tm = _RE_TWX_TICKER.match(event_id)
    if not tm:
        return None
    strike = tm.group("strike")

    title = _strip(bet.get("title") or "")
    city_m = _RE_TWX_CITY.search(title)
    if not city_m:
        return None
    city = city_m.group("city").strip()

    cmps = _RE_TWX_CMP.findall(title)
    if len(cmps) != 1:
        return None
    op, n = cmps[0]

    # Cross-check title number vs ticker strike.
    if float(n) != float(strike):
        return None

    n_disp = _fmt_num(n)
    # Title comparator is the YES framing. side=yes keeps it, side=no inverts.
    if op == "<":
        if side == "yes":
            return f"Bet {city}'s high under {n_disp}°F"
        return f"Bet {city}'s high {n_disp}°F or above"
    else:  # op == ">"
        if side == "yes":
            return f"Bet {city}'s high over {n_disp}°F"
        return f"Bet {city}'s high {n_disp}°F or below"


# ── threshold crypto (KXBTCD / KXETHD / PM crypto slug) ───────────────────────

def _try_threshold_crypto(bet: dict[str, Any], side: str) -> Optional[str]:
    event_id = bet.get("event_id") or ""
    title = _strip(bet.get("title") or "")

    # Resolve asset from ticker or title.
    asset = None
    tk_strike = None
    tm = _RE_CRYPTO_TICKER.match(event_id.upper())
    if tm:
        asset = tm.group("asset")
        tk_strike = tm.group("strike")
    else:
        low = (event_id + " " + title).lower()
        if "bitcoin" in low or "btc" in low:
            asset = "BTC"
        elif "ethereum" in low or "eth" in low:
            asset = "ETH"
        else:
            return None
    # Title cross-check for asset words too.
    tlow = title.lower()
    if asset == "BTC" and "eth" in tlow and "btc" not in tlow and "bitcoin" not in tlow:
        return None
    if asset == "ETH" and "btc" in tlow and "eth" not in tlow and "ethereum" not in tlow:
        return None

    # Require a side-pinned win-clause. Find the framing word ("NO ("/"YES ("
    # or "— NO ="/"— YES =") and capture the comparator phrase + $ figure.
    # Lock onto the clause whose documented side == bets.side.
    side_word = side.upper()
    # Look for "<SIDE> (" framing or "— <SIDE> =" lead.
    framing = re.search(
        r"(?:[—-]\s*)?" + side_word + r"\s*[\(=]", title, re.IGNORECASE
    )
    if not framing:
        return None
    # Bound the comparator search to THIS side's clause only. The comparator
    # search must NOT cross into the opposite side's clause — otherwise a bet-
    # side clause that carries no $-figure leaks the OTHER side's comparator and
    # inverts direction (CROSS-CLAUSE LEAK, E-051 stop-ship). Cut the tail at the
    # first clause delimiter after the framing word: the matching ')' of a
    # "<SIDE> (...)" parenthetical, or the next "—"/"/" segment break.
    tail_start = framing.start()
    rest = title[framing.end():]
    if title[framing.end() - 1] == "(":
        # Parenthetical clause: stop at the matching close paren.
        close = rest.find(")")
        clause_end = framing.end() + (close if close != -1 else len(rest))
    else:
        # "— SIDE = ..." lead: stop at the next clause delimiter.
        delim = re.search(r"\s[—–/]\s|\s—\s", rest)
        clause_end = framing.end() + (delim.start() if delim else len(rest))
    tail = title[tail_start:clause_end]
    cmp_m = re.search(
        r"(?P<not>\bnot\b|\bn't\b|won't|wont|won’t)?\s*"
        r"(?P<cmp>ends below|below|<=|<|≤|above|>=|>|≥)\s*\$?\s*"
        r"(?P<amt>[\d,]+(?:\.\d+)?)",
        tail,
        re.IGNORECASE,
    )
    if not cmp_m:
        return None
    # NEGATION GUARD: a negation token ("not", "won't", "n't") immediately
    # before the comparator inverts the clause meaning ("NOT below" = at/above).
    # Direction inversion off a negated comparator is the negation-blindness
    # stop-ship bug; refuse rather than risk a confident wrong direction.
    if cmp_m.group("not"):
        return None
    # Also refuse if ANY negation token precedes the comparator within the
    # clause (e.g. "won't end below", "does not finish below $X") — the simple
    # adjacency check above misses words between the negation and comparator.
    pre = tail[: cmp_m.start("cmp")].lower()
    if re.search(r"\b(?:not|won't|wont|won’t|never|n't)\b|n['’]t\b", pre):
        return None
    cmp_raw = cmp_m.group("cmp").lower()
    # The amount capture ([\d,]+) greedily absorbs a trailing sentence comma
    # when the clause runs on ("…$61,500, settles 5pm"). Strip trailing
    # punctuation so the headline reads "$61,500", not "$61,500,". The numeric
    # cross-check below strips ALL commas, so magnitude is unaffected.
    amt = cmp_m.group("amt").rstrip(",.")

    under_set = {"ends below", "below", "<", "<=", "≤"}
    over_set = {"above", ">", ">=", "≥"}
    if cmp_raw in under_set:
        verb = "BELOW"
    elif cmp_raw in over_set:
        verb = "ABOVE"
    else:
        return None

    # Cross-check the title $ figure vs the ticker strike (within $1 after
    # rounding ticker up to the title figure). Display uses the title figure.
    amt_val = float(amt.replace(",", ""))
    if tk_strike is not None:
        if abs(round(float(tk_strike)) - round(amt_val)) > 1:
            # Allow the .99 sentinel rounding up (61499.99 -> 61500).
            if abs(round(float(tk_strike) + 0.01) - round(amt_val)) > 1:
                return None

    return f"Bet {asset} {verb} ${amt}"


# ── bin weather (Kalshi KXHIGH*-B*) ───────────────────────────────────────────

def _try_bin(bet: dict[str, Any], side: str) -> Optional[str]:
    event_id = bet.get("event_id") or ""
    tm = _RE_BIN_TICKER.match(event_id)
    if not tm:
        return None
    bx = float(tm.group("bx"))

    title = _strip(bet.get("title") or "")
    city_m = _RE_TWX_CITY.search(title)
    if not city_m:
        return None
    city = city_m.group("city").strip()

    rm = _RE_BIN_RANGE.search(title)
    if not rm:
        return None
    lo, hi = rm.group("lo"), rm.group("hi")

    # Optional cross-check: -B midpoint should sit in [lo, hi].
    if not (float(lo) <= bx <= float(hi)):
        return None

    if side == "yes":
        return f"Bet {city}'s high IS {lo}-{hi}°F"
    return f"Bet {city}'s high is NOT {lo}-{hi}°F"


# ── polymarket head-to-head (E-026 enriched, non-O/U) ─────────────────────────

def _try_pm_h2h(bet: dict[str, Any], side: str) -> Optional[str]:
    book = (bet.get("book") or "").lower()
    event_id = bet.get("event_id") or ""
    is_slug = book == "polymarket" or not event_id.upper().startswith("KX")
    if not is_slug:
        return None

    title = _strip(bet.get("title") or "")
    m = _RE_PM_TAG.search(title)
    if not m:
        return None
    tagside = m.group("tagside").lower()
    outcome = m.group("outcome").strip()

    # Over/Under routes elsewhere — _try_ou owns these. The guard must catch
    # BOTH the bare word ("Under") AND a number riding in the same label
    # ("Under 44.5", "Over 8.5", "Under 2.5 goals"); otherwise the direction
    # word gets mistaken for a competitor team and we emit "Back Under 44.5"
    # — a confident wrong headline (E-051 stop-ship). Match a LEADING
    # over/under token, not the exact whole string.
    if re.match(r"(?:over|under)\b", outcome, re.IGNORECASE):
        return None
    if tagside != side:
        return None

    # The body before the tag MUST contain an "A vs. B" head-to-head matchup,
    # else the outcome is a non-competitor selection ("outside range") — refuse.
    body = title[: m.start()].strip().rstrip("—-").strip()
    vs_m = _RE_PM_VS.match(body)
    if not vs_m:
        return None
    team_a = vs_m.group("a").strip()
    team_b = vs_m.group("b").strip()
    # Drop a trailing parenthetical descriptor on the matchup names
    # (e.g. "Luis Gurule (Bantamweight, Prelims)" -> "Luis Gurule").
    team_a = re.sub(r"\s*\([^)]*\)\s*$", "", team_a).strip()
    team_b = re.sub(r"\s*\([^)]*\)\s*$", "", team_b).strip()

    # Fuzzy-map outcome to one of {A, B}; recover opponent.
    def _matches(name: str) -> bool:
        nl, ol = name.lower(), outcome.lower()
        if nl in ol or ol in nl:
            return True
        ntok = set(re.findall(r"[a-z0-9]+", nl))
        otok = set(re.findall(r"[a-z0-9]+", ol))
        return bool(ntok & otok)

    a_match = _matches(team_a)
    b_match = _matches(team_b)
    if a_match and not b_match:
        opponent = team_b
        return f"Back {outcome} (to beat {opponent})"
    if b_match and not a_match:
        opponent = team_a
        return f"Back {outcome} (to beat {opponent})"
    # Neither matched -> the outcome is a NON-COMPETITOR selection
    # ("Draw", "Tie", "Neither", "outside range"). Naming it as a team to
    # "Back" is a confident wrong headline (E-051 stop-ship on 3-way / soccer
    # markets). Refuse — a missing headline beats a wrong one.
    # Both matched -> ambiguous which side the outcome names. Also refuse.
    return None


# ── classify + dispatch ───────────────────────────────────────────────────────

_DETECTORS = (
    _try_game,
    _try_ou,
    _try_threshold_weather,
    _try_threshold_crypto,
    _try_bin,
    _try_pm_h2h,
)


def position_headline(bet: dict[str, Any]) -> Optional[str]:
    """Translate a bet's contract side into the concrete real-world ACTION.

    Returns a one-line headline string (e.g. "Back Texas (to beat Boston)",
    "Bet UNDER 10.5 total runs", "Bet BTC BELOW $61,500") when type + direction
    + number/team can be determined confidently. Returns ``None`` otherwise —
    the caller then renders today's display unchanged (regression-safe).

    Pure and total: no I/O, no mutation, never raises. Per E-051 a WRONG
    headline is a stop-ship correctness bug while a MISSING one is acceptable,
    so refuse (None) is the default and emit is the exception.
    """
    try:
        if not isinstance(bet, dict):
            return None
        side = _side(bet)
        if side is None:
            return None

        matches = []
        for det in _DETECTORS:
            try:
                out = det(bet, side)
            except Exception:
                out = None
            if out:
                matches.append(out)

        # Must match exactly one detector. Zero or 2+ -> None.
        if len(matches) != 1:
            return None
        return matches[0]
    except Exception:
        return None
