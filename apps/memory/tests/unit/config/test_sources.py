from collections.abc import Iterator
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tree.config import sources as sources_module
from tree.config.sources import (
    BACKFILL_PATH,
    LISTEN_PATH,
    SubstackArticleSource,
    SubstackRssSource,
    build_uri_sources,
    default_configured_sources,
    load_sources,
    parse_uri_token,
)

_BACKFILL_URIS = ["https://example.com/a-blog-post", "https://example.com/another"]
_LISTEN_URIS = ["https://example.substack.com/feed"]
_SOURCE_TYPES = st.sampled_from(["substack_rss", "web", "huggingface_dataset"])


@pytest.fixture
def checkout(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """A fake repo root holding both source files, with the cwd outside it."""

    root = tmp_path / "checkout"
    (root / "sources").mkdir(parents=True)
    for path, uris in ((BACKFILL_PATH, _BACKFILL_URIS), (LISTEN_PATH, _LISTEN_URIS)):
        (root / path).write_text("".join(f"- uri: {uri}\n" for uri in uris))
    monkeypatch.setattr(sources_module, "_REPO_ROOT", root)
    monkeypatch.chdir(tmp_path)
    return root


@pytest.fixture
def cold_default_sources() -> Iterator[None]:
    default_configured_sources.cache_clear()
    yield
    default_configured_sources.cache_clear()


class TestLoadSources:
    def test_files_are_concatenated_in_argument_order(self, checkout: Path) -> None:
        entries = load_sources([LISTEN_PATH, BACKFILL_PATH])

        assert [entry.uri for entry in entries] == [*_LISTEN_URIS, *_BACKFILL_URIS]

    def test_the_default_set_is_both_committed_files(
        self, checkout: Path, cold_default_sources: None
    ) -> None:
        uris = {entry.uri for entry in default_configured_sources()}

        assert uris == {*_BACKFILL_URIS, *_LISTEN_URIS}

    def test_a_default_path_resolves_from_the_cwd_of_an_installed_package(
        self, checkout: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """In a managed run the module sits in site-packages and the cwd is the clone."""

        monkeypatch.setattr(sources_module, "_REPO_ROOT", tmp_path / "install-prefix")
        monkeypatch.chdir(checkout)

        assert [entry.uri for entry in load_sources([LISTEN_PATH])] == _LISTEN_URIS

    def test_a_missing_relative_path_names_both_places_searched(
        self, checkout: Path, tmp_path: Path
    ) -> None:
        with pytest.raises(FileNotFoundError) as error:
            load_sources(["does/not/exist.yaml"])

        assert str(checkout / "does/not/exist.yaml") in str(error.value)
        assert str(tmp_path / "does/not/exist.yaml") in str(error.value)

    def test_a_missing_absolute_path_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            load_sources([tmp_path / "nope.yaml"])


class TestParseUriToken:
    @given(uri=st.text(alphabet="aé/:?&=", max_size=20), source_type=_SOURCE_TYPES)
    def test_a_type_suffix_is_split_off_whatever_the_uri_holds(
        self, uri: str, source_type: str
    ) -> None:
        assert parse_uri_token(f"{uri}={source_type}") == (uri, source_type)

    @pytest.mark.parametrize(
        "token",
        [
            "https://example.com",
            "https://www.youtube.com/feeds/videos.xml?channel_id=UCsBjURrPoezykLs9Eqg",
            "https://example.com/page=notarealtype",
        ],
    )
    def test_a_token_without_a_known_type_stays_whole(self, token: str) -> None:
        assert parse_uri_token(token) == (token, None)


class TestBuildUriSources:
    def test_an_explicit_type_wins_over_inference(self) -> None:
        (source,) = build_uri_sources([("https://example.com/post", "substack_rss")])

        assert isinstance(source, SubstackRssSource)

    def test_a_typed_substack_url_types_the_others_on_its_custom_domain(self) -> None:
        _, article = build_uri_sources(
            [
                ("https://customblog.com/feed", "substack_rss"),
                ("https://customblog.com/p/some-article", None),
            ]
        )

        assert isinstance(article, SubstackArticleSource)

    def test_a_huggingface_dataset_is_refused_even_among_valid_uris(self) -> None:
        with pytest.raises(ValueError, match="org/dataset"):
            build_uri_sources(
                [
                    ("https://example.com/post", None),
                    ("org/dataset", "huggingface_dataset"),
                ]
            )
