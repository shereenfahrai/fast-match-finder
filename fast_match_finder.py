#!/usr/bin/env python3

import argparse
import asyncio
import aiohttp
import re
from rapidfuzz.fuzz import partial_ratio
import time
from urllib.parse import urljoin, urldefrag, urlparse


# How many worker tasks fetch pages at once.
# Hardcoded for simplicity (prompt doesn't require a CLI flag)
CONCURRENCY = 10


def get_cli_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Fast Match Finder (shallow crawl + fuzzy match)."
    )

    parser.add_argument(
        "--term",
        required=True,
        help="Term to search for (fuzzy matching).",
    )
    parser.add_argument(
        "--url",
        required=True,
        help="Starting URL to crawl from.",
    )
    parser.add_argument(
        "--max-matches",
        type=int,
        default=5,
        help="Stop after finding this many matches (default: 5).",
    )

    limiter = parser.add_mutually_exclusive_group(required=False)
    limiter.add_argument(
        "--max-depth",
        type=int,
        help="Maximum link depth to crawl (e.g., 2).",
    )
    limiter.add_argument(
        "--max-seconds",
        type=float,
        help="Maximum crawl time in seconds (e.g., 10).",
    )

    parser.add_argument(
        "--fuzzy-threshold",
        type=float,
        default=85.0,
        help="Fuzzy match threshold from 0-100 (default: 85). Higher = stricter.",
    )

    parser.add_argument(
        "--debug",
        action="store_true",
        help="Print debug info (useful while building/testing).",
    )

    return parser.parse_args()


async def fetch_page_html(session: aiohttp.ClientSession, url: str) -> str | None:
    """
    Fetch one URL and return HTML text if it's an HTML page; otherwise None.
    Passes in shared session so we don't create a new network session per URL (faster, more reliable)
    """
    try:
        async with session.get(url) as response:
            content_type = response.headers.get("Content-Type", "")

            # Only process HTML pages (skip PDFs/images/etc.)
            if "text/html" not in content_type:
                return None

            return await response.text()

    except asyncio.TimeoutError:
        return None
    except aiohttp.ClientError:
        return None



# --- Text processing helpers ---
# These helpers convert raw HTML into clean text and perform fuzzy matching in a way that is resilient to
# formatting differences (case, punctuation, spacing).

# Matches <script>...</script> and <style>...</style> blocks
_SCRIPT_STYLE_RE = re.compile(
    r"<(script|style).*?>.*?</\1>",
    re.IGNORECASE | re.DOTALL,
)

# Matches any HTML tag like <p>, <div>, <a href="...">
_TAG_RE = re.compile(r"<[^>]+>")

# Matches one or more whitespace characters (spaces, newlines, tabs)
_WS_RE = re.compile(r"\s+")

# Matches anything that is NOT a word character or whitespace like punctuation
_NONWORD_RE = re.compile(r"[^\w\s]+")


def html_to_text(html: str) -> str:
    """
    Convert raw HTML into visible text only (removing scripts, styles, tags).

    """
    html = _SCRIPT_STYLE_RE.sub(" ", html)
    text = _TAG_RE.sub(" ", html)
    text = _WS_RE.sub(" ", text).strip()
    return text


def normalize(text: str) -> str:
    """
    Normalize text so comparisons are more reliable (lowercase, no punctuation, normalized whitespace).

    """
    text = text.lower()
    text = _NONWORD_RE.sub(" ", text)
    text = _WS_RE.sub(" ", text).strip()
    return text


def fuzzy_score(term: str, page_text: str) -> float:
    """
    Compute fuzzy similarity score (0-100) using RapidFuzz's partial_ratio, which is good for matching
    short terms within longer text.

    """
    return float(partial_ratio(term, page_text))


def find_snippet(original_text: str, normalized_term: str, radius: int = 120) -> str:
    """
    Extract a small snippet of text around where the term likely appears.

    """
    normalized_text = normalize(original_text)
    index = normalized_text.find(normalized_term)

    # If we can't find an exact position, return the start
    # of the page as a fallback snippet.
    if index == -1:
        snippet = original_text[: radius * 2].strip()
        return snippet + "…" if len(original_text) > radius * 2 else snippet

    # Map normalized index back to original text position (roughly)
    approx_index = int(
        (index / max(1, len(normalized_text))) * len(original_text)
    )

    start = max(0, approx_index - radius)
    end = min(len(original_text), approx_index + radius)
    snippet = original_text[start:end].strip()

    if start > 0:
        snippet = "…" + snippet
    if end < len(original_text):
        snippet = snippet + "…"

    return snippet

# --- Link extraction + domain rules ---

# Regex to find href="..." attributes in HTML and extract URLs inside them
_HREF_RE = re.compile(r'href=["\'](.*?)["\']', re.IGNORECASE)

def is_http_url(url: str) -> bool:
    """Only allow http/https URLs (not ftp/mailto/file/etc.)"""
    try:
        scheme = urlparse(url).scheme.lower()
        return scheme in ("http", "https")
    except Exception:
        return False


def is_same_exact_domain(start_host: str, candidate_url: str) -> bool:
    """
    Requirement: ignore external links AND subdomains.
    We enforce exact hostname match (netloc must be identical).
    """
    try:
        return urlparse(candidate_url).netloc.lower() == start_host
    except Exception:
        return False


def extract_links(html: str, base_url: str) -> list[str]:
    """
    Simple href extraction from HTML.
    - Finds all href="..." links, filters out non-HTTP(S) links
    - Converts relative links to absolute
    - Removes fragments (#page-section)
    """
    links: list[str] = []

    # Find every href="..." occurrence in the HTML
    for m in _HREF_RE.finditer(html):
        href = m.group(1).strip()

        # Skip empty hrefs and non-HTTP(S) schemes
        if not href or href.startswith(("mailto:", "javascript:", "tel:", "ftp:", "file:")):
            continue

        # Convert relative URLs into absolute URLs 
        absolute = urljoin(base_url, href)
        # Remove URL fragments (#page-section)
        absolute, _frag = urldefrag(absolute)
        links.append(absolute) 

    return links


async def crawl_and_find_matches(args) -> tuple[list[dict], int, float]:
    """
    Crawl starting at args.url and find up to args.max_matches matching pages.

    Stop conditions:
    1) EARLY EXIT: stop immediately when we find args.max_matches matches 
    2) Stop when there are no more URLs left to crawl (queue empty)
    3) If user provided --max-depth, do not go deeper than that
    4) If user provided --max-seconds, stop when time runs out
    """

    start_url = args.url

    # We use hostname (netloc) to enforce "same exact domain" rule
    start_host = urlparse(start_url).netloc.lower()

    max_depth = args.max_depth       # can be None (i.e. no depth limit)
    max_seconds = args.max_seconds   # can be None (i.e. no time limit)

    term_norm = normalize(args.term)

    # visited prevents re-crawling the same URL repeatedly to avoid loops
    visited: set[str] = set()

    # queue holds (url, depth) items that workers will crawl
    queue: asyncio.Queue[tuple[str, int]] = asyncio.Queue()

    # matches = results list (each match = url + score + snippet)
    matches: list[dict] = []

    # stop_event = shared signal for all workers to stop immediately if set
    stop_event = asyncio.Event()

    # lock to protect shared matches list during updates
    matches_lock = asyncio.Lock()

    visited.add(start_url)
    queue.put_nowait((start_url, 0)) 

    start_time = time.perf_counter() 
    pages_scanned = 0

    timeout = aiohttp.ClientTimeout(total=8.0)

    async with aiohttp.ClientSession(timeout=timeout) as session:

        async def worker() -> None:
            """
            One worker:
            - takes a URL from the queue
            - fetches it
            - fuzzy-matches it
            - enqueues its links (if allowed)
            Stops when stop_event is set or queue runs dry
            """
            nonlocal pages_scanned # add nonlocal to modify outer variable

            while True:
                # EARLY EXIT: if we already have enough matches, stop immediately
                if stop_event.is_set():
                    return

                # TIME LIMIT: if user provided max_seconds and time is up, stop
                if max_seconds is not None:
                    elapsed = time.perf_counter() - start_time
                    if elapsed >= max_seconds:
                        stop_event.set()
                        return

                # Try to get work from the queue.
                try:
                    url, depth = await asyncio.wait_for(queue.get(), timeout=0.25)
                except asyncio.TimeoutError:
                    # If there's nothing in the queue, and no one added anything recently, assume we're done and exit
                    if queue.empty():
                        return
                    continue

                # Fetch HTML for this URL (returns None on errors or non-HTML pages)
                html = await fetch_page_html(session, url)
                pages_scanned += 1

                if html:
                    text = html_to_text(html)

                    text_norm = normalize(text)

                    score = fuzzy_score(term_norm, text_norm)

                    # If the score passes the threshold, treat it as match
                    if score >= args.fuzzy_threshold:
                        snippet = find_snippet(text, term_norm)

                        # Add to matches list (with lock to avoid race conditions)
                        async with matches_lock: 
                            matches.append(
                                {"url": url, "score": score, "snippet": snippet}
                            )

                            # EARLY EXIT TRIGGER: As soon as we reach max_matches, tell everyone to stop
                            if len(matches) >= args.max_matches:
                                stop_event.set()

                    # If we are NOT stopping, enqueue this page's links
                    if not stop_event.is_set():
                        # DEPTH LIMIT: If max_depth is None => unlimited depth
                        # If max_depth is set => only enqueue deeper links if depth < max_depth
                        depth_allows_more = (max_depth is None) or (depth < max_depth)

                        if depth_allows_more:
                            for link in extract_links(html, url):
                                if not is_http_url(link):
                                    continue

                                if not is_same_exact_domain(start_host, link):
                                    continue

                                if link in visited:
                                    continue

                                visited.add(link)
                                queue.put_nowait((link, depth + 1))

                # Mark this queue item as complete
                queue.task_done() 

        # Launch multiple workers (this is the actual concurrency)
        workers = [asyncio.create_task(worker()) for _ in range(CONCURRENCY)]
        await asyncio.gather(*workers) # wait for all workers to finish

    elapsed = time.perf_counter() - start_time

    # Sort matches by best score first (nice output)
    matches.sort(key=lambda m: m["score"], reverse=True) 

    # Return matches (possibly > max_matches due to timing; we slice in main)
    return matches, pages_scanned, elapsed




def main() -> None:
    args = get_cli_args()

    if args.debug:
        print("Parsed arguments:")
        print(f"  term        = {args.term!r}")
        print(f"  url         = {args.url!r}")
        print(f"  max_matches = {args.max_matches}")
        print(f"  max_depth   = {args.max_depth}")
        print(f"  max_seconds = {args.max_seconds}")


    async def run_once():
        matches, pages_scanned, elapsed = await crawl_and_find_matches(args)

        # Keep only up to max_matches (safety slice) in case of race condition
        matches = matches[: args.max_matches] # create new list with only the first N items

        print("\n=== Crawl Summary ===")
        print(f"Target term       : {args.term!r}")
        print(f"Start URL         : {args.url}")
        print(f"Matches requested : {args.max_matches}")
        print(f"Matches found     : {len(matches)}")
        print(f"Pages scanned     : {pages_scanned}")
        print(f"Elapsed time (s)  : {elapsed:.2f}")

        if pages_scanned > 0:
            avg_ms = (elapsed / pages_scanned) * 1000.0 # divide elapsed time by pages scanned to get average; multiply by 1000 to convert to ms
            print(f"Avg ms per page   : {avg_ms:.1f}")

        print(f"Concurrency used  : {CONCURRENCY}")

        if args.max_depth is not None:
            print(f"Max depth limit   : {args.max_depth}")
        if args.max_seconds is not None:
            print(f"Max seconds limit : {args.max_seconds}")

        if not matches:
            print("\nNo matches found.")
            return

        print("\n=== Matches ===")
        for i, m in enumerate(matches, start=1):
            print(f"\n[{i}] {m['url']}")
            print(f"Score  : {m['score']:.1f}")
            print(f"Snippet: {m['snippet']}")


    asyncio.run(run_once())



if __name__ == "__main__":
    main()