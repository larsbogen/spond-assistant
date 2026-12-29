"""Local travel estimates and overlaps. No addresses are sent to routing services."""

from datetime import UTC, datetime, timedelta

from .config import TransportConfig
from .errors import ConfigurationError
from .models import BusyPeriod, FamilyEvent, Trip


def plan(
    events: list[FamilyEvent],
    config: TransportConfig,
    now: datetime,
    busy: list[BusyPeriod],
    minutes: int | None = None,
    buffer: int | None = None,
) -> list[Trip]:
    if any(value is not None and not 0 <= value <= 720 for value in (minutes, buffer)):
        raise ConfigurationError("Antall minutter må være mellom 0 og 720.")
    venues = {name.casefold().strip(): value for name, value in config.venues.items()}
    margin = config.buffer_minutes if buffer is None else buffer
    trips: list[Trip] = []
    ends: dict[str, datetime] = {}
    for event in events:
        if not event.start or event.cancelled or event.start <= now:
            continue
        people = [p for p in event.people if p.status in {"accepted", "unanswered"}]
        if not people:
            continue
        duration = (
            minutes
            if minutes is not None
            else venues.get((event.location or "").strip().casefold(), config.default_minutes)
        )
        arrival = min(event.meeting_time or event.start, event.start).astimezone(UTC)
        departure = (
            (arrival - timedelta(minutes=duration + margin)) if duration is not None else None
        )
        trips.append(
            Trip(
                event_id=event.id,
                heading=event.heading,
                people=[p.person for p in people],
                location=event.location,
                arrival=arrival,
                departure=departure,
                travel_minutes=duration,
                buffer_minutes=margin,
                tentative=all(p.status == "unanswered" for p in people),
            )
        )
        ends[event.id] = event.end or event.start
    trips.sort(key=lambda trip: trip.departure or trip.arrival)
    # From departure until activity end, one driver may be occupied. A
    # simultaneous event at the same venue can share the ride.
    for i, trip in enumerate(trips):
        start = trip.departure or trip.arrival
        end = ends[trip.event_id]
        for earlier in trips[:i]:
            if (
                earlier.location
                and trip.location
                and earlier.location.casefold() == trip.location.casefold()
            ):
                continue
            if min(ends[earlier.event_id], end) > max(now, start):
                earlier.coordination.append(trip.heading)
                trip.coordination.append(earlier.heading)
        for interval in busy:
            if max(start, now, interval.start.astimezone(UTC)) < min(
                end, interval.end.astimezone(UTC)
            ):
                trip.coordination.append(interval.heading)
    return trips
