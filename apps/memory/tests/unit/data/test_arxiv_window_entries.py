"""``arxiv_window_entries``: the HuggingFace offset-window math."""

from hypothesis import given
from hypothesis import strategies as st

from tree.config.sources import HuggingFaceDatasetSource
from tree.data.huggingface.arxiv_dataset_pipeline import (
    ARXIV_DATASET_ID,
    arxiv_window_entries,
)


def _hf(*, max_samples: int, num_workers: int) -> HuggingFaceDatasetSource:
    return HuggingFaceDatasetSource(
        uri=ARXIV_DATASET_ID,
        max_samples=max_samples,
        num_workers=num_workers,
        fetch_content=True,
    )


@given(max_samples=st.integers(0, 5000), num_workers=st.integers(1, 40))
def test_windows_tile_the_range_without_gap_or_overlap(
    max_samples: int, num_workers: int
) -> None:
    entry = _hf(max_samples=max_samples, num_workers=num_workers)
    configured = entry.model_copy()

    windows = arxiv_window_entries(entry)

    assert len(windows) == min(num_workers, max_samples)
    next_row = 0
    for window in windows:
        assert (window.offset or 0) == next_row
        assert window.max_samples >= 1
        assert (window.uri, window.fetch_content) == (entry.uri, True)
        next_row += window.max_samples
    assert next_row == max_samples
    assert entry == configured


def test_the_remainder_goes_to_the_last_window() -> None:
    windows = arxiv_window_entries(_hf(max_samples=1000, num_workers=3))

    assert [(w.offset, w.max_samples) for w in windows] == [
        (0, 333),
        (333, 333),
        (666, 334),
    ]
