"""Shared reference geodata for globe placement.

US_STATE_CENTROIDS is standard-reference state internal-point
coordinates (same public-geodata confidence level as the static ports/
capitals layers already used on the globe) -- used to place a lead on
the map when all the pipeline has on file is a state code, not a
geocoded street address. This is state-level placement, not an exact
location: several leads in the same state will render at (or very near)
the same point. MasterLogEntry has no address field to geocode more
precisely; if one gets added later, swap this for real geocoding.
"""

US_STATE_CENTROIDS: dict[str, tuple[float, float]] = {
    "AL": (32.806671, -86.791130), "AK": (61.370716, -152.404419), "AZ": (33.729759, -111.431221),
    "AR": (34.969704, -92.373123), "CA": (36.116203, -119.681564), "CO": (39.059811, -105.311104),
    "CT": (41.597782, -72.755371), "DE": (39.318523, -75.507141), "FL": (27.766279, -81.686783),
    "GA": (33.040619, -83.643074), "HI": (21.094318, -157.498337), "ID": (44.240459, -114.478828),
    "IL": (40.349457, -88.986137), "IN": (39.849426, -86.258278), "IA": (42.011539, -93.210526),
    "KS": (38.526600, -96.726486), "KY": (37.668140, -84.670067), "LA": (31.169546, -91.867805),
    "ME": (44.693947, -69.381927), "MD": (39.063946, -76.802101), "MA": (42.230171, -71.530106),
    "MI": (43.326618, -84.536095), "MN": (45.694454, -93.900192), "MS": (32.741646, -89.678696),
    "MO": (38.456085, -92.288368), "MT": (46.921925, -110.454353), "NE": (41.125370, -98.268082),
    "NV": (38.313515, -117.055374), "NH": (43.452492, -71.563896), "NJ": (40.298904, -74.521011),
    "NM": (34.840515, -106.248482), "NY": (42.165726, -74.948051), "NC": (35.630066, -79.806419),
    "ND": (47.528912, -99.784012), "OH": (40.388783, -82.764915), "OK": (35.565342, -96.928917),
    "OR": (44.572021, -122.070938), "PA": (40.590752, -77.209755), "RI": (41.680893, -71.511780),
    "SC": (33.856892, -80.945007), "SD": (44.299782, -99.438828), "TN": (35.747845, -86.692345),
    "TX": (31.054487, -97.563461), "UT": (40.150032, -111.862434), "VT": (44.045876, -72.710686),
    "VA": (37.769337, -78.169968), "WA": (47.400902, -121.490494), "WV": (38.491226, -80.954453),
    "WI": (44.268543, -89.616508), "WY": (42.755966, -107.302490), "DC": (38.897438, -77.026817),
}


def state_centroid(state: str | None) -> tuple[float, float] | None:
    if not state:
        return None
    return US_STATE_CENTROIDS.get(state.strip().upper())


def spread_within_state(coords: tuple[float, float], seed: str, radius_deg: float = 1.2) -> tuple[float, float]:
    """Fans leads out around their state centroid so a state with many
    leads reads as a lit-up cluster instead of one stacked dot.

    Deterministic per lead (seeded by its uid), so a lead sits in the same
    spot on every refresh. This is display spread only -- the position is
    still state-level, not the merchant's real address."""
    import hashlib
    import math

    digest = hashlib.sha256(seed.encode()).digest()
    angle = int.from_bytes(digest[:4], "big") / 2**32 * 2 * math.pi
    distance = math.sqrt(int.from_bytes(digest[4:8], "big") / 2**32) * radius_deg
    lat, lon = coords
    return (lat + distance * math.sin(angle), lon + distance * math.cos(angle) / max(math.cos(math.radians(lat)), 0.2))
