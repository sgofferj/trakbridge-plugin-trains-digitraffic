import asyncio
from datetime import datetime, timedelta, timezone

from plugin.trains_digitraffic import (
    COT_TYPE_TRAIN,
    TrainsDigitrafficPlugin,
)


def make_plugin(**config) -> TrainsDigitrafficPlugin:
    return TrainsDigitrafficPlugin(config)


def now_iso(offset_seconds: int = 0) -> str:
    stamp = datetime.now(timezone.utc) + timedelta(seconds=offset_seconds)
    return stamp.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def make_train(
    train_number: int = 1,
    train_type: str = "IC",
    category: str = "Long-distance",
    operator: str = "vr",
    commuter_line: str = "",
    locations=None,
) -> dict:
    if locations is None:
        locations = [
            {
                "speed": 142,
                "timestamp": now_iso(),
                "location": [24.938, 60.215],
            }
        ]
    return {
        "trainNumber": train_number,
        "departureDate": "2026-12-05",
        "commuterLineid": commuter_line,
        "trainType": {
            "name": train_type,
            "trainCategory": {"name": category},
        },
        "operator": {"shortCode": operator},
        "trainLocations": locations,
    }


def process(plugin, train, now=None):
    now = now or datetime.now(timezone.utc)
    return plugin._process_train(train, plugin._get_filters(), now)


def test_matches_any_empty_matches_all():
    assert TrainsDigitrafficPlugin._matches_any("anything", "") is True


def test_matches_any_exact_and_wildcard():
    assert TrainsDigitrafficPlugin._matches_any("IC", "IC,S") is True
    assert TrainsDigitrafficPlugin._matches_any("ic", "IC") is True
    assert TrainsDigitrafficPlugin._matches_any("759", "7*") is True
    assert TrainsDigitrafficPlugin._matches_any("550", "7*") is False


def test_process_train_basic():
    plugin = make_plugin()
    result = process(plugin, make_train())

    assert result is not None
    assert result["uid"] == "trains-vr-2026-12-05-1"
    assert result["name"] == "VR IC 1"
    assert result["cot_type"] == COT_TYPE_TRAIN
    assert result["lat"] == 60.215
    assert result["lon"] == 24.938
    assert abs(result["speed"] - (142 / 3.6)) < 1e-6
    # Only one fix available: no bearing can be derived yet.
    assert result["course"] == 0.0
    assert "#train" in result["description"]
    assert result["description"].endswith("#train")
    assert "Train number: 1" in result["description"]
    assert "Train type: IC" in result["description"]
    assert "Train category: Long-distance" in result["description"]
    assert "Operator: vr" in result["description"]
    assert "Departure date: 2026-12-05" in result["description"]


def moving_train(east_offset: float = 0.001):
    """Train moving due east at ~60.215 N (newest fix first)."""
    return make_train(
        locations=[
            {
                "speed": 100,
                "timestamp": now_iso(),
                "location": [24.938 + east_offset, 60.215],
            },
            {
                "speed": 100,
                "timestamp": now_iso(-6),
                "location": [24.938, 60.215],
            },
        ]
    )


def test_process_train_derives_course_from_fixes():
    plugin = make_plugin()
    result = process(plugin, moving_train())

    assert result is not None
    assert abs(result["course"] - 90.0) < 1.0
    assert "Course: 90 deg" in result["description"]


def test_process_train_keeps_last_course_when_standing_still():
    plugin = make_plugin()
    process(plugin, moving_train())

    stopped = make_train(
        locations=[
            {"speed": 0, "timestamp": now_iso(), "location": [24.939, 60.215]},
            {"speed": 0, "timestamp": now_iso(-6), "location": [24.939, 60.215]},
        ]
    )
    result = process(plugin, stopped)

    assert result is not None
    assert abs(result["course"] - 90.0) < 1.0


def test_process_train_ignores_fixes_with_too_large_gap():
    plugin = make_plugin()
    train = make_train(
        locations=[
            {"speed": 100, "timestamp": now_iso(), "location": [24.939, 60.215]},
            {"speed": 100, "timestamp": now_iso(-3600), "location": [24.938, 60.215]},
        ]
    )
    result = process(plugin, train)

    assert result is not None
    assert result["course"] == 0.0


def test_process_train_commuter_line_in_callsign_and_remarks():
    plugin = make_plugin()
    result = process(
        plugin,
        make_train(
            train_number=1234,
            train_type="S",
            category="Commuter",
            commuter_line="Z",
        ),
    )

    assert result is not None
    assert result["name"] == "VR Z 1234"
    assert "Commuter line: Z" in result["description"]


def test_filters_are_anded():
    plugin = make_plugin(
        train_number_filter="1",
        train_type_filter="IC",
        train_category_filter="Long-distance",
        operator_filter="vr",
    )
    assert process(plugin, make_train()) is not None

    assert process(plugin, make_train(train_number=2)) is None
    assert process(plugin, make_train(train_type="S")) is None
    assert process(plugin, make_train(category="Commuter")) is None
    assert process(plugin, make_train(operator="other")) is None


def test_filter_wildcards_and_case_insensitivity():
    plugin = make_plugin(
        train_type_filter="i*",
        train_category_filter="long*",
        operator_filter="VR",
    )
    assert process(plugin, make_train(train_type="IC")) is not None
    assert process(plugin, make_train(train_type="S")) is None


def test_process_train_without_locations_is_skipped():
    plugin = make_plugin()
    assert process(plugin, make_train(locations=[])) is None


def test_process_train_without_coordinates_is_skipped():
    plugin = make_plugin()
    train = make_train(
        locations=[
            {"speed": 10, "timestamp": now_iso(), "location": []},
        ]
    )
    assert process(plugin, train) is None


def test_process_train_stale_location_is_skipped():
    plugin = make_plugin()
    train = make_train(
        locations=[
            {
                "speed": 10,
                "timestamp": now_iso(-3600),
                "location": [24.938, 60.215],
            }
        ]
    )
    assert process(plugin, train) is None


def test_process_train_zero_speed_and_missing_speed():
    plugin = make_plugin()
    train = make_train(
        locations=[
            {"timestamp": now_iso(), "location": [24.938, 60.215]},
        ]
    )
    result = process(plugin, train)
    assert result is not None
    assert result["speed"] == 0.0


class FakeResponse:
    def __init__(self, payload):
        self._payload = payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        return False

    def raise_for_status(self):
        return None

    async def json(self, content_type=None):
        return self._payload


class FakeSession:
    def __init__(self, payload):
        self._payload = payload

    def post(self, *args, **kwargs):
        return FakeResponse(self._payload)


def test_fetch_locations_parses_graphql_payload():
    plugin = make_plugin()
    session = FakeSession({"data": {"currentlyRunningTrains": [make_train()]}})
    locations = asyncio.run(plugin.fetch_locations(session))

    assert len(locations) == 1
    assert locations[0]["uid"] == "trains-vr-2026-12-05-1"


def test_fetch_locations_returns_empty_on_graphql_errors():
    plugin = make_plugin()
    session = FakeSession({"errors": [{"message": "boom"}]})
    assert asyncio.run(plugin.fetch_locations(session)) == []
