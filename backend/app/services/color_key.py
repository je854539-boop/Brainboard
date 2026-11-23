"""The floor's calendar color code -- the stage language the sales floor
actually runs on, as one source of truth for every Brainboard surface
(globe, scans, scorecards).

Google Calendar stores an event's color as a `colorId` string "1".."11";
an event with no colorId shows in the calendar's own default color. The
floor assigns each color one meaning (whose move it is), so the color on
a lead's calendar event IS its pipeline stage.

Path:      Default -> Tangerine -> (Banana drip) -> Sage -> Flamingo ->
           Lavender -> Grape -> Blueberry -> Basil
Off-ramps: Graphite (lost, revisit -- needs a date), Tomato (dead)
Retired:   Peacock (kept here only so an old event still renders and
           gets flagged, never assigned on purpose)

Hex values are Google Calendar's current event-color palette, so a lead
on the globe is the same color it is on the calendar.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ColorStage:
    color_id: str | None  # Google Calendar colorId; None = calendar default
    name: str
    hex: str
    stage: str
    whose_move: str
    anim: str  # how the globe draws it -- see globe.html COLOR_ANIM
    order: int  # left-to-right position on the path (off-ramps after)
    active: bool  # counts as live pipeline (lit up) vs parked/dead/retired


DEFAULT = ColorStage(None, "Default", "#039BE5", "New lead", "Ours: first contact", "static", 0, True)

COLOR_KEY: dict[str, ColorStage] = {
    "6": ColorStage("6", "Tangerine", "#F4511E", "Owes docs", "Merchant", "pulse_slow", 1, True),
    "5": ColorStage("5", "Banana", "#F6BF26", "Drip: one call + one good-morning text daily", "Ours: nurture", "flicker", 2, True),
    "2": ColorStage("2", "Sage", "#33B679", "Docs in, building the file", "Ours", "solid", 3, True),
    "4": ColorStage("4", "Flamingo", "#E67C73", "Submitted", "Funder", "pulse", 4, True),
    "1": ColorStage("1", "Lavender", "#7986CB", "Offer made", "Merchant", "ring", 5, True),
    "3": ColorStage("3", "Grape", "#8E24AA", "Contract out", "Merchant", "halo", 6, True),
    "9": ColorStage("9", "Blueberry", "#3F51B5", "Signed", "Funder", "pulse_fast", 7, True),
    "10": ColorStage("10", "Basil", "#0B8043", "Funded -- Funded Watch + 50% clock", "Ours: retain", "beacon", 8, True),
    "8": ColorStage("8", "Graphite", "#616161", "Lost, revisit (date required)", "Parked", "dim", 9, False),
    "11": ColorStage("11", "Tomato", "#D50000", "Dead (reason required)", "Closed", "hidden", 10, False),
    "7": ColorStage("7", "Peacock", "#039BE5", "RETIRED -- recolor this event", "Flag", "flash", 11, False),
}

_BY_NAME = {s.name.lower(): s for s in [DEFAULT, *COLOR_KEY.values()]}

# Fallback for leads with no calendar color seen yet: the closest color
# for each Master Log status. The calendar color always wins once known,
# because the floor recolors the calendar first.
STATUS_FALLBACK: dict[str, str] = {
    "New lead": "Default",
    "App Sent": "Tangerine",
    "Docs Owed": "Tangerine",
    "Chase Docs": "Tangerine",
    "Docs in": "Sage",
    "In Negotiation": "Lavender",
    "Offer Made Not Sold": "Lavender",
    "Funded": "Basil",
    "Deal Stalled Proxy Pass": "Graphite",
    "Lost To Competitor": "Graphite",
    "Ghosted": "Banana",
    "Sold Deal Killed": "Tomato",
    "Dog Shit": "Tomato",
}


def stage_for_color_id(color_id: str | None) -> ColorStage:
    """Calendar colorId -> stage. Missing/blank/unknown ids are Default,
    matching how Google Calendar itself renders them."""
    if not color_id:
        return DEFAULT
    return COLOR_KEY.get(str(color_id).strip(), DEFAULT)


def stage_for_name(name: str | None) -> ColorStage | None:
    if not name:
        return None
    return _BY_NAME.get(name.strip().lower())


def effective_stage(calendar_color_id: str | None, calendar_color_known: bool, status_value: str | None) -> tuple[ColorStage, str]:
    """The stage a lead is drawn with, plus where it came from:
    "calendar" when the event's color has been read, otherwise
    "status-fallback" (derived from the Master Log status)."""
    if calendar_color_known:
        return stage_for_color_id(calendar_color_id), "calendar"
    fallback = stage_for_name(STATUS_FALLBACK.get(status_value or "", "Default")) or DEFAULT
    return fallback, "status-fallback"


def legend() -> list[dict]:
    """Ordered legend rows for the UI."""
    stages = sorted([DEFAULT, *COLOR_KEY.values()], key=lambda s: s.order)
    return [
        {
            "color_id": s.color_id,
            "name": s.name,
            "hex": s.hex,
            "stage": s.stage,
            "whose_move": s.whose_move,
            "anim": s.anim,
            "order": s.order,
            "active": s.active,
        }
        for s in stages
    ]
