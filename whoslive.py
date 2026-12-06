#!/usr/bin/env python3
"""Check Twitch.tv for top category streams and tracked streamers."""

from __future__ import annotations

import argparse
import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import os
import sys
import urllib.error
import urllib.request
import webbrowser

DEFAULT_STREAMERS = [
    "GuyThatDies",
    "Barricade",
    "Alkaizerx",
    "Angormus",
    "CrimsonCasts",
    "cArn_",
    "ds_lily",
]

DEFAULT_CATEGORIES = [
    "Path of Exile 2",
]

CATEGORY_ALIASES = {
    "poe": "Path of Exile",
    "poe1": "Path of Exile",
    "poe2": "Path of Exile 2",
    "d4": "Diablo IV",
    "le": "Last Epoch",
    "jc": "Just Chatting",
}

TOP_PER_CATEGORY = 4
MAX_PER_CATEGORY = 5

TWITCH_GQL_URL = "https://gql.twitch.tv/gql"
# Public web Client-Id used by twitch.tv's web player
TWITCH_WEB_CLIENT_ID = "kimne78kx3ncx6brgo4mv6wki5h1ko"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)

USER_GQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    login
    displayName
    stream {
      id
      title
      viewersCount
      createdAt
      game {
        name
      }
    }
  }
}
""".strip()

GAME_TOP_GQL_QUERY = """
query($name: String!, $first: Int!, $options: GameStreamOptions) {
  game(name: $name) {
    name
    displayName
    streams(first: $first, options: $options) {
      edges {
        node {
          id
          title
          viewersCount
          createdAt
          broadcaster {
            login
            displayName
          }
          game {
            name
          }
        }
      }
    }
  }
}
""".strip()

SEARCH_CATEGORY_GQL_QUERY = """
query($query: String!) {
  searchCategories(query: $query, first: 1) {
    edges {
      node {
        name
        displayName
      }
    }
  }
}
""".strip()

ANSI_RED = "\x1b[91m"
ANSI_YELLOW = "\x1b[93m"
ANSI_RESET = "\x1b[0m"


@dataclass
class ChannelStatus:
    requested_name: str
    display_name: str
    login: str
    exists: bool
    is_live: bool
    is_tracked: bool = False
    game: str | None = None
    viewers: int | None = None
    title: str | None = None
    started_at: str | None = None

    @property
    def label(self) -> str:
        if self.display_name.lower() != self.login.lower():
            return f"{self.display_name} ({self.login})"
        return self.display_name

    @property
    def url(self) -> str:
        return f"https://www.twitch.tv/{self.login}"

    @property
    def streamlink_cmd(self) -> str:
        return f'streamlink "--twitch-disable-ads" twitch.tv/{self.login} best'


def enable_windows_ansi() -> bool:
    if os.name != "nt":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


def format_uptime(started_at: str | None) -> str | None:
    if not started_at:
        return None
    try:
        started = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
        delta = datetime.now(timezone.utc) - started
        total_minutes = max(0, int(delta.total_seconds() // 60))
        hours, minutes = divmod(total_minutes, 60)
        if hours > 0:
            return f"{hours}h {minutes:02d}m"
        return f"{minutes}m"
    except ValueError:
        return None


def resolve_category_alias(raw: str) -> str:
    cleaned = raw.strip()
    return CATEGORY_ALIASES.get(cleaned.lower(), cleaned)


def _gql_post(payload: list[dict], timeout: float = 10.0) -> list[dict]:
    req = urllib.request.Request(
        TWITCH_GQL_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Client-Id": TWITCH_WEB_CLIENT_ID,
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        results = json.loads(resp.read().decode("utf-8"))
    if not isinstance(results, list) or len(results) != len(payload):
        raise RuntimeError("Unexpected response format from Twitch GraphQL API.")
    return results


def _parse_game_edges(
    edges: list[dict],
    fallback_cat: str,
    tracked_set: set[str],
) -> list[ChannelStatus]:
    streams: list[ChannelStatus] = []
    for edge in edges:
        node = (edge or {}).get("node")
        if not node:
            continue
        broadcaster = node.get("broadcaster") or {}
        login = (broadcaster.get("login") or "").lower()
        if not login:
            continue
        display_name = broadcaster.get("displayName") or login
        game_name = ((node.get("game") or {}).get("name")) or fallback_cat
        streams.append(
            ChannelStatus(
                requested_name=display_name,
                display_name=display_name,
                login=login,
                exists=True,
                is_live=True,
                is_tracked=login in tracked_set,
                game=game_name,
                viewers=node.get("viewersCount"),
                title=node.get("title"),
                started_at=node.get("createdAt"),
            )
        )
    return streams


def fetch_twitch_data(
    requested_categories: list[str],
    top_n: int,
    tracked_streamers: list[str],
    english_only: bool = True,
    timeout: float = 10.0,
) -> tuple[list[str], dict[str, list[ChannelStatus]], list[ChannelStatus]]:
    """Fetch top category streams and tracked streamer statuses."""
    categories = [resolve_category_alias(c) for c in requested_categories]
    stream_options = {"broadcasterLanguages": ["EN"]} if english_only else None

    payload: list[dict] = [
        {
            "query": GAME_TOP_GQL_QUERY,
            "variables": {
                "name": cat,
                "first": top_n,
                "options": stream_options,
            },
        }
        for cat in categories
    ] + [
        {
            "query": USER_GQL_QUERY,
            "variables": {"login": name.lower()},
        }
        for name in tracked_streamers
    ]

    results = _gql_post(payload, timeout=timeout)

    tracked_set = {name.lower() for name in tracked_streamers}
    canonical_categories: list[str] = []
    category_streams: dict[str, list[ChannelStatus]] = {}

    for raw_cat, entry in zip(categories, results[: len(categories)]):
        if "errors" in entry and not entry.get("data"):
            raise RuntimeError(f"Twitch GraphQL error for '{raw_cat}': {entry['errors']}")

        game_data = (entry.get("data") or {}).get("game")

        # Fallback: if exact category name wasn't found, search Twitch categories
        if game_data is None:
            search_res = _gql_post(
                [{"query": SEARCH_CATEGORY_GQL_QUERY, "variables": {"query": raw_cat}}],
                timeout=timeout,
            )[0]
            search_edges = (
                ((search_res.get("data") or {}).get("searchCategories") or {}).get("edges")
                or []
            )
            if search_edges and (search_edges[0] or {}).get("node"):
                matched_name = search_edges[0]["node"]["name"]
                retry_res = _gql_post(
                    [
                        {
                            "query": GAME_TOP_GQL_QUERY,
                            "variables": {
                                "name": matched_name,
                                "first": top_n,
                                "options": stream_options,
                            },
                        }
                    ],
                    timeout=timeout,
                )[0]
                game_data = (retry_res.get("data") or {}).get("game")

        if game_data is None:
            canonical_name = raw_cat
            if canonical_name not in category_streams:
                canonical_categories.append(canonical_name)
                category_streams[canonical_name] = []
            continue

        canonical_name = game_data.get("name") or raw_cat
        edges = ((game_data.get("streams") or {}).get("edges")) or []
        if canonical_name not in category_streams:
            canonical_categories.append(canonical_name)
        category_streams[canonical_name] = _parse_game_edges(
            edges, canonical_name, tracked_set
        )

    # Parse tracked streamers
    tracked_statuses: list[ChannelStatus] = []
    for requested_name, entry in zip(tracked_streamers, results[len(categories) :]):
        user = (entry.get("data") or {}).get("user")
        if user is None:
            tracked_statuses.append(
                ChannelStatus(
                    requested_name=requested_name,
                    display_name=requested_name,
                    login=requested_name.lower(),
                    exists=False,
                    is_live=False,
                    is_tracked=True,
                )
            )
            continue

        stream = user.get("stream")
        game_info = (stream or {}).get("game") or {}
        login = (user.get("login") or requested_name).lower()
        tracked_statuses.append(
            ChannelStatus(
                requested_name=requested_name,
                display_name=user.get("displayName") or requested_name,
                login=login,
                exists=True,
                is_live=stream is not None,
                is_tracked=True,
                game=game_info.get("name"),
                viewers=stream.get("viewersCount") if stream else None,
                title=stream.get("title") if stream else None,
                started_at=stream.get("createdAt") if stream else None,
            )
        )

    return canonical_categories, category_streams, tracked_statuses


def merge_categories(
    categories: list[str],
    category_streams: dict[str, list[ChannelStatus]],
    tracked_statuses: list[ChannelStatus],
    max_per_category: int = MAX_PER_CATEGORY,
) -> tuple[dict[str, list[ChannelStatus]], list[ChannelStatus]]:
    """Merge live tracked streamers into their categories, prioritizing tracked up to max_per_category."""
    cat_lookup = {cat.lower(): cat for cat in categories}
    tracked_by_cat: dict[str, dict[str, ChannelStatus]] = {cat: {} for cat in categories}
    other_live: list[ChannelStatus] = []

    for ts in tracked_statuses:
        if not ts.is_live:
            continue
        matched_cat = cat_lookup.get((ts.game or "").lower())
        if matched_cat is not None:
            tracked_by_cat[matched_cat][ts.login] = ts
        else:
            other_live.append(ts)

    sorted_categories: dict[str, list[ChannelStatus]] = {}
    for cat in categories:
        tracked_items = list(tracked_by_cat[cat].values())
        tracked_items.sort(
            key=lambda s: (s.viewers is not None, s.viewers or 0), reverse=True
        )
        selected = tracked_items[:max_per_category]
        seen_logins = {s.login for s in selected}

        others = [
            s for s in category_streams.get(cat, []) if s.login not in seen_logins
        ]
        others.sort(
            key=lambda s: (s.viewers is not None, s.viewers or 0), reverse=True
        )
        remaining = max(0, max_per_category - len(selected))
        selected.extend(others[:remaining])

        sorted_categories[cat] = selected

    other_live.sort(key=lambda s: (s.viewers is not None, s.viewers or 0), reverse=True)
    return sorted_categories, other_live


def print_stream_entry(
    s: ChannelStatus,
    use_color: bool,
    include_game: bool = False,
) -> None:
    live_tag = f"{ANSI_RED}LIVE{ANSI_RESET}" if use_color else "LIVE"
    cmd_text = (
        f"{ANSI_YELLOW}{s.streamlink_cmd}{ANSI_RESET}"
        if use_color
        else s.streamlink_cmd
    )

    meta_parts: list[str] = []
    if include_game and s.game:
        meta_parts.append(s.game)
    if s.viewers is not None:
        meta_parts.append(f"{s.viewers:,} viewers")
    uptime = format_uptime(s.started_at)
    if uptime:
        meta_parts.append(f"up {uptime}")
    meta = f" ({' | '.join(meta_parts)})" if meta_parts else ""

    print(f"  [{live_tag}] {s.label}{meta}")
    if s.title:
        print(f"         Title: {s.title}")
    print(f"         Watch: {cmd_text}")


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Display top Twitch streams in a category (default: Path of Exile 2) "
            "along with tracked streamers."
        )
    )
    parser.add_argument(
        "streamers",
        nargs="*",
        default=DEFAULT_STREAMERS,
        help="Optional Twitch usernames to track instead of the default list.",
    )
    parser.add_argument(
        "-c",
        "--category",
        dest="categories",
        action="append",
        metavar="CATEGORY",
        help=(
            "Category to display (e.g., '-c poe', '-c poe2', '-c \"Just Chatting\"'). "
            "Can be passed multiple times. Defaults to 'Path of Exile 2'."
        ),
    )
    parser.add_argument(
        "-t",
        "--top",
        type=int,
        default=TOP_PER_CATEGORY,
        help=f"Number of top streams to fetch per category (default: {TOP_PER_CATEGORY}).",
    )
    parser.add_argument(
        "-m",
        "--max",
        dest="max_per_category",
        type=int,
        default=MAX_PER_CATEGORY,
        help=f"Maximum total streams displayed per category (default: {MAX_PER_CATEGORY}).",
    )
    parser.add_argument(
        "-a",
        "--all-languages",
        action="store_true",
        help="Include streams in all languages (default: English only).",
    )
    parser.add_argument(
        "-o",
        "--open",
        action="store_true",
        help="Open all live tracked streams in your default web browser.",
    )
    parser.add_argument(
        "--no-color",
        action="store_true",
        help="Disable ANSI colors in output.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Output results as JSON.",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args(sys.argv[1:] if argv is None else argv)
    requested_categories = args.categories or DEFAULT_CATEGORIES

    try:
        categories, category_streams, tracked_statuses = fetch_twitch_data(
            requested_categories,
            max(1, args.top),
            args.streamers,
            english_only=not args.all_languages,
        )
    except urllib.error.URLError as exc:
        print(f"Error connecting to Twitch: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"Failed to check Twitch status: {exc}", file=sys.stderr)
        return 2

    merged_categories, other_live = merge_categories(
        categories,
        category_streams,
        tracked_statuses,
        max_per_category=max(1, args.max_per_category),
    )
    offline = [s for s in tracked_statuses if s.exists and not s.is_live]
    missing = [s for s in tracked_statuses if not s.exists]

    if args.json:
        def serialize(s: ChannelStatus) -> dict:
            return {
                "name": s.display_name,
                "login": s.login,
                "tracked": s.is_tracked,
                "live": s.is_live,
                "game": s.game,
                "viewers": s.viewers,
                "uptime": format_uptime(s.started_at),
                "title": s.title,
                "url": s.url,
                "streamlink_cmd": s.streamlink_cmd,
            }

        print(
            json.dumps(
                {
                    "categories": {
                        cat: [serialize(s) for s in streams]
                        for cat, streams in merged_categories.items()
                    },
                    "other_tracked_live": [serialize(s) for s in other_live],
                    "offline_tracked": [s.display_name for s in offline],
                    "not_found": [s.requested_name for s in missing],
                },
                indent=2,
            )
        )
        return 0

    use_color = (
        not args.no_color
        and not os.environ.get("NO_COLOR")
        and sys.stdout.isatty()
    )
    if use_color:
        enable_windows_ansi()

    for idx, cat in enumerate(categories):
        if idx > 0:
            print()
        streams = merged_categories.get(cat, [])
        print(f"{cat.upper()} ({len(streams)} shown):")
        print("-" * 60)
        if streams:
            for s in streams:
                print_stream_entry(s, use_color=use_color, include_game=False)
        else:
            print("  No live streams found.")

    if other_live:
        other_summary = ", ".join(
            f"{s.display_name} ({s.game})" if s.game else s.display_name
            for s in other_live
        )
        print(f"\nLive in other categories (tracked): {other_summary}")

    if offline:
        offline_names = ", ".join(s.display_name for s in offline)
        print(f"\nOffline (tracked): {offline_names}")

    if missing:
        missing_names = ", ".join(s.requested_name for s in missing)
        print(f"\nNot found on Twitch: {missing_names}")

    if args.open:
        for s in tracked_statuses:
            if s.is_live:
                webbrowser.open(s.url)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
