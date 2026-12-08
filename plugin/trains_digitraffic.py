# trains_digitraffic.py from
# https://github.com/sgofferj/trakbridge-plugin-trains-digitraffic.git
#
# Copyright Stefan Gofferje
#
# Licensed under the Gnu General Public License Version 3 or higher (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at https://www.gnu.org/licenses/gpl-3.0.en.html

"""
Fintraffic Digitraffic train tracking plugin for TrakBridge.

Polls the Digitraffic railway GraphQL API for currently running trains and
emits CoT events for their latest known GPS position.
"""

import asyncio
import fnmatch
import math
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from plugins.base_plugin import (
    BaseGPSPlugin,
    PluginConfigField,
)
from services.logging_service import get_module_logger

logger = get_module_logger(__name__)

DIGITRAFFIC_GRAPHQL_URL = "https://rata.digitraffic.fi/api/v2/graphql/graphql"
DIGITRAFFIC_USER = "trakbridge-plugin-trains-digitraffic/0.1.1"

# ATAK has no dedicated civilian railway vehicle type; the HSL plugin uses the
# same generic multi-passenger vehicle type for trains.
COT_TYPE_TRAIN = "a-f-G-E-V-C-M"

# Digitraffic GPS devices report every ~6 s, but a train's latest known fix can
# be older when the unit has no GPS or the device is switched off. Drop fixes
# older than this to avoid stale icons on the map.
MAX_LOCATION_AGE_SECONDS = 900

# Digitraffic's train locations contain speed, accuracy, timestamp and position
# but no heading/bearing. The course is therefore derived from the two most
# recent fixes of a train. Fixes are ~6 s apart, so the pair must be close
# together in time and far enough apart in space to give a usable bearing.
MIN_COURSE_DISTANCE_METERS = 10.0
MAX_COURSE_GAP_SECONDS = 120.0

GRAPHQL_QUERY = """
{
  currentlyRunningTrains {
    trainNumber
    departureDate
    commuterLineid
    trainType {
      name
      trainCategory { name }
    }
    operator { shortCode }
    trainLocations(orderBy: {timestamp: DESCENDING}, take: 5) {
      speed
      timestamp
      location
    }
  }
}
"""


def _parse_fix_time(timestamp: Any) -> Optional[datetime]:
    """Parse a Digitraffic timestamp into an aware UTC datetime."""
    if not timestamp:
        return None
    try:
        parsed = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _distance_meters(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Great-circle distance between two WGS84 points in meters."""
    radius = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = phi2 - phi1
    dlambda = math.radians(lon2 - lon1)
    hav = (
        math.sin(dphi / 2) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2) ** 2
    )
    return 2 * radius * math.asin(math.sqrt(hav))


def _bearing_degrees(lon1: float, lat1: float, lon2: float, lat2: float) -> float:
    """Initial true bearing in degrees (0..360) from point 1 to point 2."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dlambda = math.radians(lon2 - lon1)
    y = math.sin(dlambda) * math.cos(phi2)
    x = math.cos(phi1) * math.sin(phi2) - math.sin(phi1) * math.cos(phi2) * math.cos(
        dlambda
    )
    return (math.degrees(math.atan2(y, x)) + 360.0) % 360.0


class TrainsDigitrafficPlugin(BaseGPSPlugin):  # type: ignore[misc]
    """Fintraffic Digitraffic real-time train tracking integration"""

    PLUGIN_NAME = "trains_digitraffic"

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        # Last known course per train UID. Used when a poll has no pair of
        # fixes far enough apart to derive a bearing (e.g. train at a stand).
        self._last_courses: Dict[str, float] = {}

    @classmethod
    def get_plugin_name(cls) -> str:
        return cls.PLUGIN_NAME

    @property
    def plugin_name(self) -> str:
        return self.PLUGIN_NAME

    @property
    def plugin_metadata(self) -> Dict[str, Any]:
        return {
            "display_name": "Digitraffic Trains Plugin",
            "description": "Real-time tracking of Finnish trains via "
            "Fintraffic Digitraffic",
            "icon": "fas fa-train",
            "category": "osint",
            "min_poll_interval": 5,
            "hide_cot_type": True,
            "config_fields": [
                PluginConfigField(
                    name="train_number_filter",
                    label="Train Number Filter",
                    field_type="text",
                    required=False,
                    default_value="",
                    placeholder="e.g., 1,59,7*",
                    help_text=(
                        "Comma-separated train numbers to show. Wildcards are "
                        "supported. Leave empty for all train numbers."
                    ),
                ),
                PluginConfigField(
                    name="train_type_filter",
                    label="Train Type Filter",
                    field_type="text",
                    required=False,
                    default_value="",
                    placeholder="e.g., IC,S,PYO",
                    help_text=(
                        "Comma-separated train type codes (trainType.name). "
                        "Wildcards are supported. Leave empty for all types."
                    ),
                ),
                PluginConfigField(
                    name="train_category_filter",
                    label="Train Category Filter",
                    field_type="text",
                    required=False,
                    default_value="",
                    placeholder="e.g., Long-distance,Commuter",
                    help_text=(
                        "Comma-separated train categories "
                        "(trainType.trainCategory). Wildcards are supported. "
                        "Leave empty for all categories."
                    ),
                ),
                PluginConfigField(
                    name="operator_filter",
                    label="Operator Filter",
                    field_type="text",
                    required=False,
                    default_value="",
                    placeholder="e.g., vr",
                    help_text=(
                        "Comma-separated operator short codes (e.g., vr). "
                        "Wildcards are supported. Leave empty for all operators."
                    ),
                ),
            ],
            "help_sections": [
                {
                    "title": "Overview",
                    "content": [
                        "This plugin polls the Fintraffic Digitraffic railway "
                        "GraphQL API and generates CoT events for trains "
                        "currently running in Finland.",
                        "All filters are combined with AND. Each filter accepts "
                        "a comma-separated list and fnmatch-style wildcards. "
                        "An empty filter matches everything.",
                        "Data source: Fintraffic / Digitraffic (CC BY 4.0).",
                    ],
                }
            ],
        }

    def _get_filters(self) -> Dict[str, str]:
        config = self.get_decrypted_config()
        return {
            "train_number": str(config.get("train_number_filter", "") or "").strip(),
            "train_type": str(config.get("train_type_filter", "") or "").strip(),
            "train_category": str(
                config.get("train_category_filter", "") or ""
            ).strip(),
            "operator": str(config.get("operator_filter", "") or "").strip(),
        }

    @staticmethod
    def _matches_any(value: Any, filter_str: str) -> bool:
        """Return True if value matches any comma-separated fnmatch pattern."""
        if not filter_str:
            return True

        text = str(value).lower()
        for pattern in filter_str.split(","):
            cleaned = pattern.strip().lower()
            if cleaned and fnmatch.fnmatch(text, cleaned):
                return True
        return False

    def _matches_train(self, train: Dict[str, Any], filters: Dict[str, str]) -> bool:
        train_type = train.get("trainType") or {}
        category = train_type.get("trainCategory") or {}
        operator = train.get("operator") or {}

        return (
            self._matches_any(train.get("trainNumber", ""), filters["train_number"])
            and self._matches_any(train_type.get("name", ""), filters["train_type"])
            and self._matches_any(category.get("name", ""), filters["train_category"])
            and self._matches_any(operator.get("shortCode", ""), filters["operator"])
        )

    def _derive_course(self, uid: str, locations: List[Dict[str, Any]]) -> float:
        """Derive a train's course from its most recent GPS fixes.

        Digitraffic reports no heading for train locations, so the bearing is
        calculated between the newest fix and the newest earlier fix that is
        far enough away (and close enough in time) to give a usable direction.
        The API returns ``trainLocations`` newest first.
        """
        fixes: List[Tuple[Optional[datetime], float, float]] = []
        for location in locations:
            coordinates = location.get("location")
            if not isinstance(coordinates, (list, tuple)) or len(coordinates) < 2:
                continue
            try:
                lon = float(coordinates[0])
                lat = float(coordinates[1])
            except (TypeError, ValueError):
                continue
            fixes.append((_parse_fix_time(location.get("timestamp")), lon, lat))

        for old_time, old_lon, old_lat in fixes[1:]:
            new_time, new_lon, new_lat = fixes[0]
            if (
                _distance_meters(old_lon, old_lat, new_lon, new_lat)
                < MIN_COURSE_DISTANCE_METERS
            ):
                continue
            if old_time is not None and new_time is not None:
                gap = (new_time - old_time).total_seconds()
                if gap < 0 or gap > MAX_COURSE_GAP_SECONDS:
                    continue
            course = _bearing_degrees(old_lon, old_lat, new_lon, new_lat)
            self._last_courses[uid] = course
            return course

        return self._last_courses.get(uid, 0.0)

    def _process_train(
        self,
        train: Dict[str, Any],
        filters: Dict[str, str],
        now: datetime,
    ) -> Optional[Dict[str, Any]]:
        """Convert one Digitraffic GraphQL train into a location dict."""
        if not self._matches_train(train, filters):
            return None

        locations = train.get("trainLocations") or []
        if not locations:
            return None

        location = locations[0]
        coordinates = location.get("location")
        if not isinstance(coordinates, (list, tuple)) or len(coordinates) < 2:
            return None

        try:
            lon = float(coordinates[0])
            lat = float(coordinates[1])
        except (TypeError, ValueError):
            return None

        timestamp_raw = location.get("timestamp")
        timestamp = (
            str(timestamp_raw)
            if timestamp_raw
            else now.strftime("%Y-%m-%dT%H:%M:%S.%fZ")
        )

        try:
            fix_time = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
            if fix_time.tzinfo is None:
                fix_time = fix_time.replace(tzinfo=timezone.utc)
            if (now - fix_time).total_seconds() > MAX_LOCATION_AGE_SECONDS:
                return None
        except ValueError:
            pass

        speed_kmh = location.get("speed") or 0
        try:
            speed = float(speed_kmh) / 3.6
        except (TypeError, ValueError):
            speed = 0.0

        train_number = str(train.get("trainNumber", ""))
        departure_date = str(train.get("departureDate", ""))
        train_type_name = str((train.get("trainType") or {}).get("name", ""))
        train_category = str(
            ((train.get("trainType") or {}).get("trainCategory") or {}).get("name", "")
        )
        operator = str((train.get("operator") or {}).get("shortCode", ""))
        commuter_line = str(train.get("commuterLineid") or "")

        label = commuter_line or train_type_name
        name_parts = [operator.upper() if operator else "TRAIN"]
        if label:
            name_parts.append(label)
        if train_number:
            name_parts.append(train_number)
        name = " ".join(name_parts)

        operator_key = (operator or "unknown").lower()
        uid = f"trains-{operator_key}-{departure_date}-{train_number}"
        course = self._derive_course(uid, locations)

        remark_lines = [
            f"Train number: {train_number or 'n/a'}",
            f"Train type: {train_type_name or 'n/a'}",
            f"Train category: {train_category or 'n/a'}",
            f"Operator: {operator or 'n/a'}",
            f"Departure date: {departure_date or 'n/a'}",
        ]
        if commuter_line:
            remark_lines.append(f"Commuter line: {commuter_line}")
        remark_lines.append(f"Speed: {speed_kmh} km/h")
        if course:
            remark_lines.append(f"Course: {course:.0f} deg")
        remark_lines.append(f"Position updated: {timestamp}")
        remark_lines.append("#train")

        return {
            "uid": uid,
            "cot_type": COT_TYPE_TRAIN,
            "lat": lat,
            "lon": lon,
            "hae": 0,
            "name": name,
            "speed": speed,
            "course": course,
            "description": "\n".join(remark_lines),
            "timestamp": timestamp,
        }

    async def fetch_locations(
        self, session: aiohttp.ClientSession
    ) -> List[Dict[str, Any]]:
        filters = self._get_filters()
        now = datetime.now(timezone.utc)

        try:
            timeout = aiohttp.ClientTimeout(total=15)
            headers = {
                "Digitraffic-User": DIGITRAFFIC_USER,
                "Accept-Encoding": "gzip",
                "Content-Type": "application/json",
            }
            async with session.post(
                DIGITRAFFIC_GRAPHQL_URL,
                json={"query": GRAPHQL_QUERY},
                headers=headers,
                timeout=timeout,
            ) as response:
                response.raise_for_status()
                data = await response.json(content_type=None)
        except (
            aiohttp.ClientError,
            asyncio.TimeoutError,
            ValueError,
            TypeError,
        ) as exc:
            logger.error(f"Trains: Error polling Digitraffic: {exc}")
            return []

        if not isinstance(data, dict):
            logger.error("Trains: Unexpected Digitraffic response")
            return []

        errors = data.get("errors")
        if errors:
            logger.error(f"Trains: Digitraffic GraphQL errors: {errors}")
            return []

        payload = data.get("data")
        if not isinstance(payload, dict):
            logger.error("Trains: Digitraffic response has no data")
            return []

        trains = payload.get("currentlyRunningTrains") or []
        if not isinstance(trains, list):
            logger.error("Trains: Unexpected currentlyRunningTrains payload")
            return []

        locations: List[Dict[str, Any]] = []
        for train in trains:
            try:
                location = self._process_train(train, filters, now)
            except (KeyError, TypeError, ValueError) as exc:
                logger.error(f"Trains: Error processing train: {exc}")
                continue
            if location:
                locations.append(location)

        # Drop cached courses for trains that are no longer running.
        seen_uids = {location["uid"] for location in locations}
        for uid in list(self._last_courses):
            if uid not in seen_uids:
                del self._last_courses[uid]

        return locations

    def validate_config(self) -> bool:
        return True

    async def test_connection(self) -> Dict[str, Any]:
        query = "{ currentlyRunningTrains(take: 1) { trainNumber } }"
        try:
            timeout = aiohttp.ClientTimeout(total=10)
            headers = {
                "Digitraffic-User": DIGITRAFFIC_USER,
                "Accept-Encoding": "gzip",
                "Content-Type": "application/json",
            }
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    DIGITRAFFIC_GRAPHQL_URL,
                    json={"query": query},
                    headers=headers,
                    timeout=timeout,
                ) as response:
                    response.raise_for_status()
                    data = await response.json(content_type=None)
            if isinstance(data, dict) and data.get("errors"):
                return {
                    "success": False,
                    "message": f"Digitraffic GraphQL error: {data['errors']}",
                }
            return {
                "success": True,
                "message": "Digitraffic railway API reachable",
            }
        except Exception as e:  # pylint: disable=broad-exception-caught
            return {"success": False, "message": f"Digitraffic API error: {e}"}
