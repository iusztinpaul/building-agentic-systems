from datetime import UTC

from hypothesis import given
from hypothesis import strategies as st

from tree.data.youtube.types import VideoMetadata, merge_video_metadata

_METADATA = st.builds(
    VideoMetadata,
    video_id=st.just("eYaWxljC4sA"),
    title=st.none() | st.text(max_size=5),
    channel=st.none() | st.text(max_size=5),
    channel_id=st.none() | st.text(max_size=5),
    publish_date=st.none() | st.datetimes(timezones=st.just(UTC)),
    duration_seconds=st.none() | st.integers(0, 10),
    description=st.none() | st.text(max_size=5),
)


@given(base=_METADATA, override=_METADATA)
def test_merge_only_overrides_the_fields_the_override_knows(
    base: VideoMetadata, override: VideoMetadata
) -> None:
    before = base.model_dump()

    merged = merge_video_metadata(base, override).model_dump()

    known = override.model_dump(exclude_none=True)
    assert {field: merged[field] for field in known} == known
    assert {f: v for f, v in merged.items() if f not in known} == {
        f: v for f, v in before.items() if f not in known
    }
    assert base.model_dump() == before
