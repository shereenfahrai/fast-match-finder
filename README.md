# Fast Match Finder

A fast, concurrent web crawler that finds pages containing specific search terms using fuzzy matching.

## What It Does

Fast Match Finder crawls websites starting from a given URL and finds pages that match your search term. It uses fuzzy matching, so it can find similar text even with typos or variations. The crawler stays within the same domain and uses concurrent fetching to search quickly.

**Key Features:**
- 🚀 Fast concurrent crawling (10 pages at once)
- 🔍 Fuzzy matching finds similar text (handles typos)
- 🎯 Stays within the same domain
- ⏱️ Configurable limits (max matches, depth, or time)
- 📊 Shows match scores and text snippets

## Setup

### Prerequisites
- Python 3.8 or higher

### Installation

1. Clone the repository:
```bash
git clone https://github.com/shereenfahrai/fast-match-finder.git
cd fast-match-finder
```

2. Install dependencies:
```bash
pip install -r requirements.txt
```

## How to Run

### Basic Usage

```bash
python3 fast_match_finder.py --term "your search term" --url "https://example.com"
```

### Examples

**Find pages about "attorney" on a website:**
```bash
python3 fast_match_finder.py --term "attorney" --url "https://www.page-vault.com"
```

**Search with typo and lower threshold (more lenient matching):**
```bash
python3 fast_match_finder.py --term "page valt" --url "https://www.page-vault.com" --fuzzy-threshold 50
```

**Limit search depth:**
```bash
python3 fast_match_finder.py --term "example" --url "https://example.com" --max-depth 2
```

**Limit search time:**
```bash
python3 fast_match_finder.py --term "example" --url "https://example.com" --max-seconds 10
```

**Enable debug mode to see crawl statistics:**
```bash
python3 fast_match_finder.py --term "example" --url "https://example.com" --debug
```

## Options

| Option | Required | Default | Description |
|--------|----------|---------|-------------|
| `--term` | Yes | - | Search term to find (uses fuzzy matching) |
| `--url` | Yes | - | Starting URL to crawl from |
| `--max-matches` | No | 5 | Stop after finding this many matches |
| `--max-depth` | No | unlimited | Maximum link depth to crawl (can't use with --max-seconds) |
| `--max-seconds` | No | unlimited | Maximum time to crawl in seconds (can't use with --max-depth) |
| `--fuzzy-threshold` | No | 85.0 | Fuzzy match threshold (0-100). Higher = stricter matching |
| `--debug` | No | false | Print debug info including crawl statistics |

## How It Works

1. **Starts** at your specified URL
2. **Extracts** all links on the page (staying in the same domain)
3. **Fetches** up to 10 pages concurrently for speed
4. **Matches** page text against your search term using fuzzy matching
5. **Stops** when it finds enough matches or hits your limits

## Match Scoring

- **85-100**: Excellent match (default threshold is 85)
- **70-84**: Good match (may need to lower threshold)
- **50-69**: Partial match (use --fuzzy-threshold 50 or lower)
- **Below 50**: Weak or no match

