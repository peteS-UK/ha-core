"""Expose Lyrion Music Server libraries as a media source."""

from dataclasses import dataclass
from typing import Any, override
from urllib.parse import quote, unquote

from homeassistant.components.media_player import (
    BrowseError,
    MediaClass,
    MediaType,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.core import HomeAssistant

from . import SqueezeboxConfigEntry
from .browse_media import SQUEEZEBOX_ID_BY_TYPE
from .const import CONF_BROWSE_LIMIT, DEFAULT_BROWSE_LIMIT, DOMAIN


@dataclass(frozen=True)
class LibraryCategory:
    """A library category and the type of its children."""

    command: str
    child_type: MediaType
    media_class: MediaClass


CATEGORIES = {
    "albums": LibraryCategory("albums", MediaType.ALBUM, MediaClass.ALBUM),
    "artists": LibraryCategory("artists", MediaType.ARTIST, MediaClass.ARTIST),
    "genres": LibraryCategory("genres", MediaType.GENRE, MediaClass.GENRE),
    "playlists": LibraryCategory("playlists", MediaType.PLAYLIST, MediaClass.PLAYLIST),
    "tracks": LibraryCategory("titles", MediaType.TRACK, MediaClass.TRACK),
}
ITEM_CATEGORIES: dict[str, LibraryCategory] = {
    MediaType.ALBUM: LibraryCategory("album", MediaType.TRACK, MediaClass.TRACK),
    MediaType.ARTIST: LibraryCategory("artist", MediaType.ALBUM, MediaClass.ALBUM),
    MediaType.GENRE: LibraryCategory("genre", MediaType.ARTIST, MediaClass.ARTIST),
    MediaType.PLAYLIST: LibraryCategory("playlist", MediaType.TRACK, MediaClass.TRACK),
}
ITEM_CLASSES: dict[str, MediaClass] = {
    category.child_type: category.media_class for category in CATEGORIES.values()
}


def parse_identifier(identifier: str) -> tuple[str, str, str]:
    """Parse a library item identifier."""
    parts = identifier.split("/")
    if len(parts) != 3 or not all(parts):
        raise ValueError("Invalid Squeezebox media source identifier")
    entry_id, content_type, content_id = parts
    if content_type not in ITEM_CLASSES:
        raise ValueError("Invalid Squeezebox media type")
    return entry_id, content_type, unquote(content_id)


async def async_get_media_source(hass: HomeAssistant) -> MediaSource:
    """Set up the media source."""
    return SqueezeboxMediaSource(hass)


class SqueezeboxMediaSource(MediaSource):
    """Provide searchable LMS libraries."""

    name = "Lyrion Music Server"

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize the source."""
        super().__init__(DOMAIN)
        self.hass = hass

    def _entries(self) -> list[SqueezeboxConfigEntry]:
        return self.hass.config_entries.async_loaded_entries(DOMAIN)

    def _entry(self, entry_id: str) -> SqueezeboxConfigEntry:
        for entry in self._entries():
            if entry.entry_id == entry_id:
                return entry
        raise BrowseError(
            translation_domain=DOMAIN, translation_key="media_source_unavailable"
        )

    @override
    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        """LMS library items can only be played by a Squeezebox player."""
        raise Unresolvable(
            translation_domain=DOMAIN, translation_key="media_source_player_required"
        )

    @override
    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        """Browse servers and their libraries."""
        entries = self._entries()
        if not entries:
            raise BrowseError(
                translation_domain=DOMAIN, translation_key="media_source_unavailable"
            )
        parts = item.identifier.split("/") if item.identifier else []
        if not parts:
            return BrowseMediaSource(
                domain=DOMAIN,
                identifier=None,
                title=self.name,
                media_class=MediaClass.DIRECTORY,
                media_content_type=MediaType.MUSIC,
                can_play=False,
                can_expand=True,
                can_search=True,
                children=[self._server_node(entry) for entry in entries],
            )
        entry = self._entry(parts[0])
        if len(parts) == 1:
            node = self._server_node(entry)
            node.children = [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"{entry.entry_id}/{name}",
                    title=name.title(),
                    media_class=MediaClass.DIRECTORY,
                    media_content_type=MediaType.MUSIC,
                    can_play=False,
                    can_expand=True,
                    can_search=True,
                )
                for name in CATEGORIES
            ]
            return node
        if len(parts) == 2 and parts[1] in CATEGORIES:
            category = CATEGORIES[parts[1]]
            title = parts[1].title()
            browse_id = None
            can_search = True
        elif len(parts) == 3 and parts[1] in ITEM_CATEGORIES and parts[2]:
            category = ITEM_CATEGORIES[parts[1]]
            title = parts[1].title()
            browse_id = (SQUEEZEBOX_ID_BY_TYPE[parts[1]], unquote(parts[2]))
            can_search = parts[1] != MediaType.PLAYLIST
        else:
            raise BrowseError(
                translation_domain=DOMAIN, translation_key="media_source_invalid_item"
            )
        result = await self._browse(entry, category, browse_id)
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=item.identifier,
            title=result["title"] or title,
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.MUSIC,
            can_play=False,
            can_expand=True,
            can_search=can_search,
            children=self._items(entry, category, result["items"] or []),
        )

    @override
    async def async_search_media(
        self, item: MediaSourceItem, query: SearchMediaQuery
    ) -> SearchMedia:
        """Search within a server, category, or library item."""
        entries = self._entries()
        if not entries:
            raise BrowseError(
                translation_domain=DOMAIN, translation_key="media_source_unavailable"
            )
        parts = item.identifier.split("/") if item.identifier else []
        browse_id = None
        if parts:
            entries = [self._entry(parts[0])]
        if len(parts) < 2:
            categories = list(CATEGORIES.values())
        elif len(parts) == 2 and parts[1] in CATEGORIES:
            categories = [CATEGORIES[parts[1]]]
        elif (
            len(parts) == 3
            and parts[1] in ITEM_CATEGORIES
            and parts[2]
            and parts[1] != MediaType.PLAYLIST
        ):
            categories = [ITEM_CATEGORIES[parts[1]]]
            if parts[1] in (MediaType.ARTIST, MediaType.GENRE):
                categories.append(CATEGORIES["tracks"])
            browse_id = (SQUEEZEBOX_ID_BY_TYPE[parts[1]], unquote(parts[2]))
        else:
            raise BrowseError(
                translation_domain=DOMAIN, translation_key="media_source_invalid_item"
            )
        results: list[BrowseMediaSource] = []
        for entry in entries:
            for category in categories:
                if (
                    query.media_filter_classes
                    and category.media_class not in query.media_filter_classes
                ):
                    continue
                response = await self._browse(
                    entry, category, browse_id, query.search_query
                )
                results.extend(self._items(entry, category, response["items"] or []))
        return SearchMedia(result=results)

    def _server_node(self, entry: SqueezeboxConfigEntry) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=entry.entry_id,
            title=entry.title,
            media_class=MediaClass.DIRECTORY,
            media_content_type=MediaType.MUSIC,
            can_play=False,
            can_expand=True,
            can_search=True,
        )

    async def _browse(
        self,
        entry: SqueezeboxConfigEntry,
        category: LibraryCategory,
        browse_id: tuple[str, str] | None = None,
        search_query: str | None = None,
    ) -> dict[str, Any]:
        result: dict[str, Any] | None = await entry.runtime_data.server.async_browse(
            category.command,
            limit=entry.options.get(CONF_BROWSE_LIMIT, DEFAULT_BROWSE_LIMIT),
            browse_id=browse_id,
            search_query=search_query,
        )
        if result is None:
            raise BrowseError(
                translation_domain=DOMAIN, translation_key="media_source_unavailable"
            )
        return result

    def _items(
        self,
        entry: SqueezeboxConfigEntry,
        category: LibraryCategory,
        items: list[dict[str, Any]],
    ) -> list[BrowseMediaSource]:
        return [
            BrowseMediaSource(
                domain=DOMAIN,
                identifier=f"{entry.entry_id}/{category.child_type}/{quote(str(item['id']), safe='')}",
                title=item["title"],
                media_class=category.media_class,
                media_content_type=MediaType.MUSIC,
                can_play=True,
                can_expand=category.child_type in ITEM_CATEGORIES,
                can_search=category.child_type
                in (MediaType.ALBUM, MediaType.ARTIST, MediaType.GENRE),
            )
            for item in items
        ]
