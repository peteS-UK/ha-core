"""Tests for the Squeezebox media source."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry
from pytest_homeassistant.typing import WebSocketGenerator

from homeassistant.components import media_source
from homeassistant.components.media_player import (
    DOMAIN as MEDIA_PLAYER_DOMAIN,
    BrowseError,
    MediaClass,
    MediaPlayerService,
    MediaPlayerServiceArgument,
    MediaType,
    SearchMediaQuery,
)
from homeassistant.const import Platform, TargetKey
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.setup import async_setup_component

from .conftest import FAKE_VALID_ITEM_ID, mock_async_browse


@pytest.fixture
async def setup_source(
    hass: HomeAssistant, config_entry: MockConfigEntry, lms: MagicMock
) -> MockConfigEntry:
    """Set up a server, player and the media source."""
    lms.async_browse = AsyncMock(side_effect=mock_async_browse)
    with (
        patch("homeassistant.components.squeezebox.Server", return_value=lms),
        patch("homeassistant.components.squeezebox.PLATFORMS", [Platform.MEDIA_PLAYER]),
        patch(
            "homeassistant.components.squeezebox.media_player.start_server_discovery"
        ),
    ):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    assert await async_setup_component(hass, media_source.DOMAIN, {})
    return config_entry


async def test_browse_and_search_albums(
    hass: HomeAssistant,
    setup_source: MockConfigEntry,
    lms: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Search albums from the media browser and play a result."""
    root = await media_source.async_browse_media(hass, "media-source://squeezebox")
    assert root.can_search
    assert root.children
    server = await media_source.async_browse_media(
        hass, root.children[0].media_content_id
    )
    assert server.children
    albums = next(child for child in server.children if child.title == "Albums")
    assert albums.can_search

    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_source/search_media",
            "media_content_id": albums.media_content_id,
            "search_query": "Fake Item 1",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    result = response["result"]["result"][0]
    assert result["title"] == "Fake Item 1"
    assert result["media_class"] == MediaClass.ALBUM
    assert result["can_play"] and result["can_expand"]
    lms.async_browse.assert_awaited_with(
        "albums", limit=1000, browse_id=None, search_query="Fake Item 1"
    )

    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: result["media_content_type"],
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: result["media_content_id"],
        },
        blocking=True,
    )
    player = (await lms.async_get_players())[0]
    player.async_browse.assert_awaited_with(
        "titles", limit=1000, browse_id=("album_id", FAKE_VALID_ITEM_ID)
    )
    player.async_load_playlist.assert_awaited_once()


async def test_search_scope_and_filter(
    hass: HomeAssistant, setup_source: MockConfigEntry, lms: MagicMock
) -> None:
    """Search within an album and filter a server-wide search."""
    album_id = (
        f"media-source://squeezebox/{setup_source.entry_id}/album/{FAKE_VALID_ITEM_ID}"
    )
    album = await media_source.async_browse_media(hass, album_id)
    assert album.can_search
    search = await media_source.async_search_media(
        hass, album_id, SearchMediaQuery(search_query="Fake Item 1")
    )
    assert search.result[0].media_class == MediaClass.TRACK
    lms.async_browse.assert_awaited_with(
        "album",
        limit=1000,
        browse_id=("album_id", FAKE_VALID_ITEM_ID),
        search_query="Fake Item 1",
    )
    lms.async_browse.reset_mock()
    search = await media_source.async_search_media(
        hass,
        f"media-source://squeezebox/{setup_source.entry_id}",
        SearchMediaQuery(
            search_query="Fake Item 1", media_filter_classes=[MediaClass.ALBUM]
        ),
    )
    assert len(search.result) == 1
    lms.async_browse.assert_awaited_once_with(
        "albums", limit=1000, browse_id=None, search_query="Fake Item 1"
    )


async def test_player_search_delegates_to_source(
    hass: HomeAssistant,
    setup_source: MockConfigEntry,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Search a media source from the Squeezebox player browser."""
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/search_media",
            "entity_id": "media_player.test_player",
            "media_content_id": f"media-source://squeezebox/{setup_source.entry_id}/albums",
            "media_content_type": MediaType.MUSIC,
            "search_query": "Fake Item 1",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    assert response["result"]["result"][0]["media_class"] == MediaClass.ALBUM


async def test_empty_search_and_server_error(
    hass: HomeAssistant, setup_source: MockConfigEntry, lms: MagicMock
) -> None:
    """Distinguish empty LMS search results from a failed browse call."""
    identifier = f"media-source://squeezebox/{setup_source.entry_id}/albums"
    lms.async_browse.side_effect = None
    lms.async_browse.return_value = {"title": "Albums", "items": None}
    result = await media_source.async_search_media(
        hass, identifier, SearchMediaQuery(search_query="missing")
    )
    assert not result.result

    lms.async_browse.return_value = None
    with pytest.raises(BrowseError):
        await media_source.async_search_media(
            hass, identifier, SearchMediaQuery(search_query="missing")
        )


async def test_unsupported_playback(
    hass: HomeAssistant, setup_source: MockConfigEntry
) -> None:
    """Reject playback by another kind of player."""
    item = (
        f"media-source://squeezebox/{setup_source.entry_id}/album/{FAKE_VALID_ITEM_ID}"
    )
    with pytest.raises(media_source.Unresolvable):
        await media_source.async_resolve_media(hass, item, None)


@pytest.mark.parametrize(
    "identifier",
    [
        pytest.param("other/album/123", id="wrong-server"),
        pytest.param("{entry_id}/albums", id="category"),
        pytest.param("{entry_id}/album/", id="invalid-uri"),
    ],
)
async def test_invalid_playback(
    hass: HomeAssistant, setup_source: MockConfigEntry, identifier: str
) -> None:
    """Reject malformed or foreign items."""
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            MEDIA_PLAYER_DOMAIN,
            MediaPlayerService.PLAY_MEDIA,
            {
                TargetKey.ENTITY_ID: "media_player.test_player",
                MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: MediaType.MUSIC,
                MediaPlayerServiceArgument.MEDIA_CONTENT_ID: (
                    "media-source://squeezebox/"
                    + identifier.format(entry_id=setup_source.entry_id)
                ),
            },
            blocking=True,
        )


async def test_browse_and_play_track_from_player(
    hass: HomeAssistant,
    setup_source: MockConfigEntry,
    lms: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Show source tracks in the player browser and play them."""
    client = await hass_ws_client()
    await client.send_json(
        {
            "id": 1,
            "type": "media_player/browse_media",
            "entity_id": "media_player.test_player",
            "media_content_type": MediaType.MUSIC,
            "media_content_id": f"media-source://squeezebox/{setup_source.entry_id}/tracks",
        }
    )
    response = await client.receive_json()
    assert response["success"]
    track = response["result"]["children"][0]
    assert track["media_class"] == MediaClass.TRACK
    await hass.services.async_call(
        MEDIA_PLAYER_DOMAIN,
        MediaPlayerService.PLAY_MEDIA,
        {
            TargetKey.ENTITY_ID: "media_player.test_player",
            MediaPlayerServiceArgument.MEDIA_CONTENT_TYPE: track["media_content_type"],
            MediaPlayerServiceArgument.MEDIA_CONTENT_ID: track["media_content_id"],
        },
        blocking=True,
    )
    player = (await lms.async_get_players())[0]
    player.async_browse.assert_awaited_with(
        "titles", limit=1000, browse_id=("track_id", FAKE_VALID_ITEM_ID)
    )
