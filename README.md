# Goodfind

Goodfind is a small local shopping search and price watcher for macOS. It searches Ceneo product listings directly, then uses DuckDuckGo's lightweight HTML results and falls back to public Bing results if DuckDuckGo requests human verification. Search results are matched against the product name before product pages are checked. It checks public product pages for structured price and stock details, and stores verified offers and price observations in a local SQLite database.

## Start the app

Double-click `start-goodfind.command`. The app opens at <http://127.0.0.1:8765>.

To have it start in the background when you sign in, run:

```sh
.venv/bin/python launch_goodfind.py install
```

To stop and remove the background agent, run:

```sh
.venv/bin/python launch_goodfind.py uninstall
```

The app also includes `stop-goodfind.command` for stopping a manually started instance.

Goodfind builds a small local macOS notification helper and uses it for price alerts. On first use, macOS may ask you to allow notifications from Goodfind. You can change that later in System Settings → Notifications → Goodfind.

## Search and price history

- Poland is always included. Germany, Czechia, Slovakia, and Lithuania are optional and checked by default.
- Search results are limited to listings where the page exposes a product price, in-stock status, new condition, and delivery to Poland. Search-engine results that do not provide enough evidence are omitted and shown as manual source links instead.
- Prices from other currencies are converted to PLN using the European Central Bank's daily reference rates. The original amount is shown alongside the converted amount.
- A search saves listing URLs for favourited products. The background worker checks those pages hourly while Goodfind is running. It keeps observations locally and compares the current PLN price with the rolling 30-day average.
- Price history starts when a listing is first found. Hourly checks only cover saved listing URLs; run a fresh search to discover newly listed offers.

This no-fee search method uses public search and product pages without API keys or special access. Search engines and shops may change their pages or limit automated requests. If both search engines block a request, Goodfind stops automatic search and provides direct search links instead. An offer is only displayed when the app can verify the required details. Delivery costs, taxes, and final checkout totals may still need confirmation on the seller's page.

## Local data

The watchlist and price history are stored in `data/goodfind.sqlite3` on this Mac. Search page content is not retained. Goodfind uses Python's standard library only. It does not launch or automate Chrome and does not need Node.js or macOS App Management permission.
