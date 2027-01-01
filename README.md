# 🃏 CardFlow

**Scan a stack of trading cards and get priced eBay listings ready to publish.**

Feed cards through a document scanner (or drag photos in). CardFlow identifies each
card with AI, prices it from real sold comps, writes the title and item specifics,
uploads the photos, and creates an eBay draft. You review the drafts, fix anything
that needs it, and publish them all at once. Once cards are live, CardFlow also
reprices them, promotes them, and converts them to auctions.

It runs on your own computer. Your keys, listings and scans never leave your machine
except to go to the services you set up yourself (eBay, Google/OpenAI, Cloudinary).

---

## Contents

- [Features](#-features)
- [What you need](#-what-you-need)
- [Setup](#-setup) (about 30-45 minutes, once)
- [Daily use](#-daily-use)
- [Costs](#-costs)
- [Troubleshooting](#-troubleshooting)
- [Configuration reference](#-configuration-reference)
- [For developers](#-for-developers)

---

## ✨ Features

### Scanning and intake
- **Live scanner intake.** Point CardFlow at the folder your scanner saves to and press
  Start. Cards show up and identify themselves while the stack is still feeding.
  It was built on a Fujitsu fi-7160 with PaperStream Capture, but any scanner that saves
  JPEGs to a folder works.
- **Automatic front/back pairing.** Images pair up in the order they arrive (front,
  back, front, back), so filenames don't matter.
- **Single-sided and manual uploads.** No scanner? Upload photos in the sidebar. Cards
  without a back scan are fine.
- **Misfeed recovery.** If a sheet gets dropped, one click queues the leftover image as
  a single-sided card or clears the queue so pairing starts fresh.
- **Duplicate protection.** Every scan you've listed is remembered by its content, not
  its filename. Pressing Start again, or a scanner that restarts its numbering, never
  lists the same card twice.
- **Card cap with no lost scans.** Intake pauses at a set number of cards (150 by
  default) to keep the page fast. Extra scans wait in the queue until you make room.
- **Survives restarts.** Your card list is saved to disk. Close the app, reboot, come
  back: drafts and edits are still there. A card that was mid-identification when the
  app closed is flagged so you can retry it.
- **Automatic photo orientation.** Each side is shown to the AI turned all four ways and
  it picks the upright one (30 of 30 real scans right, including horizontal F1 fronts that
  PaperStream's own auto-rotation turned sideways). The upright photo is what is read and
  uploaded. A side it isn't sure about holds the card from auto-publishing.
  `AUTO_ORIENT=0` turns it off.
- **One-click rotation.** ⟲ / ⟳ buttons still fix any scan, front and back separately.
  The corrected photo is what gets uploaded.

### AI card identification
- **Gemini or OpenAI vision.** Gemini Flash is the default at roughly 1.5¢ a card.
  OpenAI GPT models are supported too.
- **Built for the details collectors search for:** parallel, serial number, print run,
  insert, rookie card, autograph, promo stamp, grade. The AI gets zoomed close-ups of
  each corner so small foil serials and card codes are readable.
- **Second-look serial check.** When a serial reading looks doubtful, a focused zoomed
  pass re-reads just the stamp.
- **Parallel checklists.** A built-in catalogue of parallels and print runs (Topps Chrome,
  Topps, Bowman and more) checks the AI's answer: a /399 in Topps Chrome Basketball can
  only be Magenta, so CardFlow fills that in. A parallel that doesn't match its serial
  is flagged.
- **A parallel library that learns.** Every card you publish is kept as a labelled
  example of its parallel (X-Refractor, Ray Wave, Blue Wave...), and future scans are
  compared against those examples. The repo ships with a starter library.
- **Free-tier fallback.** If your paid Gemini credit runs out mid-stack, CardFlow can
  switch to a free-tier key so the batch keeps going. A banner tells you when it does.
- **Out-of-credit handling.** If the AI account is empty, you get one clear banner with an
  "Add credit" link and a one-click retry for every failed card, instead of a screen of red errors.

### Card types
| Type | What's special |
|---|---|
| **Sports** (NBA, NFL, MLB, NHL, soccer, F1, UFC, WWE...) | Season years ("2025-26"), Chrome vs paper and Update vs Flagship from card codes, rookie and auto detection, Sport/League/Team specifics, Formula 1 parallel ladder |
| **Pokémon** | Checked against pokemontcg.io; rarity, reverse holo, set and number |
| **One Piece** | Checked against optcgapi.com. Tells **SP**, **Manga** and **Alt Art** apart from the base print by comparing your scan with the official card images, so a $1,000 Manga is never listed as a $2 base card |
| **Union Arena** | Full card codes and star rarities (SR★★ is written "SR 2 Star", since eBay bans the ★ symbol) |
| **Non-sport / entertainment** (Disney, Pixar, Star Wars, Marvel, Garbage Pail Kids...) | Listed in eBay's Non-Sport category with Character and Franchise specifics instead of being misfiled as sports cards |
| **ESCO music cards** (ESCO x LISA, ESCO x KATSEYE) | Subsets (PRESS PLAY, Alter Ego), foil colour, Magma Foils, /800-to-1/1 serials, hand-signed autos |

### Titles and listings
- **SEO titles in a seller's style.** Year, brand, set, player, number, insert, parallel,
  print run, RC, Auto and grade, deduplicated ("Topps Topps Chrome" never happens) and
  kept under eBay's 80-character limit without cutting off the parallel.
- **eBay-safe text.** Symbols eBay rejects (★ ™ ® ♥ ½, fullwidth characters) are
  converted or removed automatically, even in titles you type yourself.
- **Complete item specifics,** filled in for the card type. Values are trimmed to eBay's
  65-character limit so a listing never fails on a long value.
- **Title warnings** for an unusual print run (a serial read as /18 is probably /10) or
  an impossible serial (number higher than the run).
- **Year sync.** Fix the year in the title and Year Manufactured/Season follow it.
- **Category guard.** eBay's category suggestions are checked and corrected at publish
  time ("Washer & Dryer Parts" for a Disney card does happen).
- **Clean, condition-aware descriptions** with a corners/edges/surface/centering breakdown.

### Pricing
- **Sold comps first.** Prices come from sources in order of trust:
  1. your own past sales (pulled from eBay),
  2. TCG market prices (TCGplayer for Pokémon, the One Piece card database),
  3. real completed eBay sales from compsapi.com, with sold-comps.com as the backup,
  4. PriceCharting / SportsCardsPro,
  5. current eBay asking prices, adjusted down by your own measured ask-to-sold ratio.
- **Like for like.** Graded sales never price a raw card, and an accepted offer counts
  only when the amount really paid is known.
- **Cheap cards cost nothing to price.** When most live copies ask under
  `CHEAP_ASKS_UNDER`, the paid sold search is skipped and the card goes to auction.
- **Searches go to new cards.** The Repricer and Promote pages price live listings from
  saved sales and free asking prices. A picker there lets you spend searches when you want.
- **NEEDS PRICE REVIEW flag** on thin or wildly spread comps, or an unsure card ID. Bulk
  publish skips flagged cards until you've looked at them.
- **One-click comp links** to eBay sold listings, PriceCharting or SportsCardsPro for every card.

### Auctions and offers
- **Auto format choice.** Cards under a price you set (default $50) start as 7-day
  auctions; everything else is Buy It Now. Cards with an unsure identity are always
  Buy It Now.
- **Smart opening bids** from comps, never below your floor, showing what each bid nets
  after eBay fees.
- **Best Offer floors** set automatically (default 20% of price). Switching a card to
  Buy It Now turns offers on.
- **Boxed shipping for auctions that could pass $20.** eBay won't let you raise shipping
  once an auction has a bid, and eBay Standard Envelope stops at $20. So auctions for
  cards worth $15 or more (`AUCTION_BOXED_FROM`) list with your over-$20 shipping policy
  and package size from the start, even when the opening bid is low. Buy It Now keeps
  the $20 line, since it can't sell above its price.

### Publishing
- **Auto-publish while you scan.** A card goes live on eBay the moment it is identified,
  with no click, but only when every check agrees: the price comes from real sold comps,
  nothing about its identity or price is flagged, the title has no warnings, it shows no
  sign of a premium version, and it is priced under `AUTO_PUBLISH_MAX` ($100). Everything
  else waits as a draft marked **HELD FOR YOU** with the reason. Turn it off in the sidebar.
- **Possible hits always wait for you.** Serial-numbered, autographed, patch, graded, 1/1,
  SSP/case-hit, Manga and similar cards are never auto-published, never defaulted to an
  auction, and skipped by Publish all safe. A missed "/5" makes tight, confident comps for the
  base card, so these get a human look whatever the comps say.
- **Cheap cards with fuzzy comps go to auction.** When comps are thin, scattered or only
  asking prices, but the card's identity is sure and every comp is under the auction line
  ($50), it lists as a $1.99 auction and can auto-publish: the bidding sets the price.
  Unsure identities, cards with no comps, and possible hits still wait for you.
- **Sold price cross-check.** Every sold-comp price is compared with live eBay listings of
  the same search. If they ask 3x more (and $10+ more), the sold comps are probably for a
  different version and the card is held for review.
- **Review screen** for every card: edit title, price, description, format, offers and
  the opening bid, 25 cards per page.
- **Select all / Publish selected / Publish all safe.**
- **Shipping by price:** cards $20 and under use your envelope policy, cards over $20 your
  tracked policy.
- **Photos hosted on Cloudinary** automatically.
- **Results that stay on screen.** The publish summary, eBay's exact error messages and
  the listing links stay up until you dismiss them, even while scanning.
- **Scan cleanup:** published scans are moved to a `published` subfolder (or deleted) so
  the next stack starts clean.
- **Discord-ready rows** (`$ebay view <url>`) for every new listing.

### CollX pile (Card Dealer Pro)
- **Cheap cards skip eBay.** With `COLLX_UNDER` set (say `20`), a card priced under it
  gets no eBay draft. It lands in the CollX pile instead, with its title, price and photos.
- **Price-review cards stay on eBay**, so a misidentified card can't land in the cheap
  pile on a bad price.
- **One-click CSV export** for Card Dealer Pro. In CDP, go to Inventory → Import →
  Import from CSV, then send the cards to CollX from CDP. CollX has no public API, so
  Card Dealer Pro (owned by CollX) is the bulk route.
- **CDP's exact columns:** save CDP's template (Get Template on that import screen) as
  `config/cdp_template.csv` and the export fills its columns by name.
- **Move to eBay** on any pile card creates its eBay draft after all.

### Repricer page
- Loads your live listings and prices each one fresh, using the same pricing as new scans.
- Shows only the listings worth changing (default ±15%), biggest moves first, with a
  cooldown so the same cards don't churn every week.
- Bulk-select only the sold-comp-backed suggestions, then update prices on eBay in one go.
  It works on listings created outside CardFlow too, through eBay's older Trading API.
- Moves Best Offer floors onto your current policy as listings are repriced.
- **Convert to auction:** ends a stale Buy It Now listing and relaunches it as an auction
  with a suggested opening bid.

### Promote page
- Ranks listings that have sat unsold and suggests a fix for each: promote it, or
  lower the price because the comps say it's overpriced.
- **Promote from CardFlow** with eBay Promoted Listings Standard (you pay only when it
  sells). Set the ad rate per listing, update it or stop promoting, or promote every
  suggested listing at once.
- Convert to auction from the same page.

### Ended Auctions page
- **Bulk relist** auctions that ended with no bids, or whose buyer didn't pay within
  eBay's 4-day window. In one pass you can:
  - lower no-bid openers by a percent (default 20%, never below your floor);
  - change the auction length;
  - schedule them all to end on a chosen day and time (Eastern);
  - rebuild titles with the current title builder.
- Unpaid auctions keep their opening bid, since they had a real bidder.
- Edit any title or opening bid in the table before relisting. CardFlow counts how many
  times each card has been relisted.
- A rebuilt title is only used if it keeps every word of the old one. Item specifics
  are thinner than the original scan and can carry the wrong year.
- **Ship these boxed** lists sales over $20 that were listed on envelope shipping. Ship
  those tracked in a box, because eBay won't sell an envelope label over $20.
- Only CardFlow-made listings can be relisted here. Seller Hub ones are linked so you
  can relist them there.

### Markdowns page
- A **daily list of price cuts, ready to approve with one button.** Every morning at 7am
  the "CardFlow Markdowns" Windows scheduled task runs `tools/build_markdowns.py`, which
  reads your live listings and saves a plan to `data/markdown_plan.json`. It never
  changes eBay; only **Approve ticked markdowns** on the page does.
- A listing is offered a cut once it has sat unsold 14 days at its price. The new price
  is just under the cheapest live listing of the same card. Lots, other print runs,
  autos, graded copies, other grades, other parallels, other years and other card
  numbers don't count. With no such listing it gets a standard cut.
- Never more than 10% off per week, never below 80% of sold comps (or of the current
  price when there are none), never under $0.99, never a raise. Auctions are skipped.
- $100+ listings and cards whose pricing needs review are listed but left unticked.
- Untick or edit any row, then approve. Cuts go through the Repricer's update path
  (Best Offer floor and envelope/box shipping switch included), are recorded in the
  reprice history, and are listed under **Recent markdowns**. **Rebuild now** makes a
  fresh plan at any time.
- Doesn't use your sold searches: sold values come from saved searches and your own
  sales. Tune it with the `MARKDOWN_*` settings in `.env`.

### Webhooks page
- Sends listings to a program on your own computer as `POST {"url": "...", "price": 24.99}`.
  Set the URL (default `http://127.0.0.1:3000/enqueue`) and minimum price (default $20) at
  the top of the page; both are saved to `.env`. A blank URL turns webhooks off.
- **Scan Listings** shows every live listing at that price or more, with a **Send to
  Webhook** button on each. Any 2xx answer counts as sent. HTTP 409, or a 2xx with
  `{"skipped": true}` or `{"status": "skipped"}`, counts as skipped.
- **New listings are sent as they publish**, auto-published ones included. Each draft has a
  **Trigger post-publish webhook** switch, on by default from the minimum price. Auctions
  are judged by, and sent with, their market value rather than the opening bid.
- Nothing is sent twice: results are kept in `data/webhook_log.json`. If the service is
  offline the listing still publishes, and you get a small warning.

---

## 🧰 What you need

| | Required? | Cost |
|---|---|---|
| A Windows, Mac or Linux computer with **Python 3.9-3.12** | Yes | Free |
| An **eBay seller account** with business policies | Yes | Free |
| An **eBay developer account** (to get API keys) | Yes | Free |
| A **Google Gemini API key** (or an OpenAI key) | Yes | ~1.5¢ a card |
| A **Cloudinary account** (hosts listing photos) | Yes | Free tier is plenty |
| A document scanner that saves to a folder | No (you can upload photos) | |
| compsapi.com key (real sold prices) | Recommended | 100 searches/month free, or 5,000 for $9 a month |
| sold-comps.com key (backup for the above) | No | 100 lookups/month free, then $3 per 1,000 |
| PriceCharting API token | No | Paid |

---

## 🚀 Setup

### 1. Install Python and get the code

1. Install **Python 3.11** from [python.org/downloads](https://www.python.org/downloads/).
   On Windows, **tick "Add python.exe to PATH"** on the first installer screen.
2. Get CardFlow, either way:
   - **With git:** `git clone https://github.com/seth-walter/cardflow.git`
   - **Without git:** on the GitHub page click **Code → Download ZIP**, then unzip it
     somewhere outside OneDrive/Dropbox (e.g. `C:\CardFlow`).

### 2. First launch

- **Windows:** double-click **`start.bat`**.
- **Mac/Linux:** open a terminal in the folder and run `chmod +x start.sh && ./start.sh`.

The first run installs everything, creates your **`.env`** settings file from
`.env.example`, and opens it (on Windows, in Notepad). Steps 3-6 fill it in. Keep `.env`
private: it holds your passwords and tokens.

<details>
<summary>Prefer doing it by hand?</summary>

```bash
python -m venv venv
venv\Scripts\activate          # Windows
source venv/bin/activate       # Mac/Linux
pip install -r requirements.txt
copy .env.example .env         # Windows  (Mac/Linux: cp .env.example .env)
```
</details>

### 3. AI key (Gemini)

1. Go to [aistudio.google.com/apikey](https://aistudio.google.com/apikey) and click
   **Create API key**.
2. Turn on billing for that key's Google Cloud project. Free-tier keys work, but they're
   slow under rate limits and Google may use free-tier requests for training.
3. In `.env`:
   ```
   VISION_PROVIDER=gemini
   GEMINI_API_KEY=your-key
   ```
   *(Optional)* A second key from a project with billing **off** can go in
   `GEMINI_FREE_API_KEY`. It's used only if the paid key runs out of credit.

To use OpenAI instead, set `VISION_PROVIDER=openai` and `OPENAI_API_KEY` (from
[platform.openai.com/api-keys](https://platform.openai.com/api-keys)).

### 4. eBay developer keys

1. Sign up at [developer.ebay.com](https://developer.ebay.com/) with your normal eBay
   account, then open **Hi <name> → Application Keys**.
2. Create a **Production** keyset (not Sandbox). eBay first asks about *Marketplace
   Account Deletion notifications*. CardFlow stores no other users' data, so choose
   **"I do not persist eBay data"** to be exempted.
3. Copy into `.env`:
   ```
   EBAY_CLIENT_ID=      (the App ID)
   EBAY_CLIENT_SECRET=  (the Cert ID)
   ```
4. Next to the Production keyset, click **User Tokens → Get a Token from eBay via Your
   Application → Add eBay Redirect URL**. Fill in a display title, leave the URLs at
   their defaults, and save. Copy the **RuName** it shows (it looks like
   `Your_Name-YourApp-PRD-abc123-defg`) into `.env`:
   ```
   EBAY_RUNAME=
   ```

### 5. Connect your eBay account

```bash
venv\Scripts\python tools\ebay_consent.py        # Windows
venv/bin/python tools/ebay_consent.py            # Mac/Linux
```

A browser opens on eBay's sign-in page. Approve access. eBay then sends you to a page
whose address contains `code=...`. **Copy the whole address bar** and paste it into the
terminal. Your tokens are saved to `.env`, and CardFlow renews them automatically from
then on.

### 6. Shipping, payment and return policies

CardFlow uses your eBay **business policies**: one payment, one return, and **two
shipping** policies. Create any you're missing in **Seller Hub → Account → Business
policies** ([direct link](https://www.bizpolicy.ebay.com/businesspolicy/manage)):

| Policy | Suggested setup |
|---|---|
| Shipping, **$20 and under** | eBay Standard Envelope (or USPS letter), package type *Letter/Envelope*. Include a small handling fee if you like |
| Shipping, **over $20** | USPS Ground Advantage, package type *Package/Thick envelope* (tracked) |
| Payment | Immediate payment required |
| Return | Your choice (e.g. 30 days, buyer pays) |

Then run the setup helper. It lists your policies, asks which to use, saves the IDs, and
creates your shipping location from your ZIP code:

```bash
venv\Scripts\python tools\ebay_setup.py          # Windows
venv/bin/python tools/ebay_setup.py              # Mac/Linux
```

### 7. Photo hosting (Cloudinary)

1. Sign up free at [cloudinary.com](https://cloudinary.com/).
2. Your **Cloud name** is on the dashboard → `CLOUDINARY_CLOUD_NAME`.
3. **Settings (⚙) → Upload → Upload presets → Add upload preset.** Set **Signing mode:
   Unsigned**, save, and copy the preset name → `CLOUDINARY_UPLOAD_PRESET`.

### 8. Sold comps (recommended)

Sign up at [compsapi.com](https://compsapi.com) (free, 100 searches a month; 5,000 for $9)
and put the key in `COMPSAPI_KEY`.

For a backup when it is down or out of searches, sign up at
[sold-comps.com](https://sold-comps.com) (free, 100 lookups a month) and put the key in
`SOLDCOMPS_API_KEY`. More there is pay-as-you-go: $3 per 1,000, no subscription, and the
credits never expire. Either one works alone. Without both, prices come from asking prices and are
flagged as estimates. Results are cached for a week, so rescanning the same card costs
nothing.

Once you've sold a few cards, two optional tools make pricing sharper:

```bash
python tools/backfill_sales.py      # your own eBay sales become comps
python tools/calibrate_prices.py    # measures how far asks run above real sales
```

### 9. Scanner (optional)

**PaperStream Capture (Fujitsu fi-series)** settings; other scanners need the same ideas:

1. **Duplex** scanning, so each card gives a front then a back image.
2. Output **JPEG**, one file per page.
3. Save to a local folder **outside** OneDrive/Dropbox (syncing locks files mid-scan),
   and put that folder in `SCAN_INBOX_DIR`.
4. Turn **off** blank-page removal. A skipped page shifts every pair after it.
5. File names can be anything sequential.

### 10. Start it

Double-click **`start.bat`** (or run `./start.sh`). CardFlow opens at
**http://localhost:8501**. If anything required is still missing, the page lists exactly
which `.env` values to fill in.

---

## 📦 Daily use

1. **Start:** confirm the scanner folder in the sidebar and press **Start scanning**.
2. **Feed the stack.** Cards appear as *Identifying*. Safe cards go live on their own
   (*Live on eBay*, tagged *Auto*); the rest become *Drafts* under **Waiting for you**.
3. **Review.** Each waiting card says why in one yellow box (possible hit, price or title
   check). Fix the title, price or rotation; the comp links double-check the price.
4. **Publish:** tick cards and **Publish selected**, or **Publish all safe** to send
   every draft that needs no checking.
5. Read the summary that stays on screen (errors include eBay's exact message), then
   **Dismiss**.
6. **Cleanup → Clear all cards** in the sidebar when you're ready for a fresh batch.

Every so often, open **Repricer** to refresh prices on live listings, and **Promote**
to deal with cards that aren't selling.

> **Promoting** needs one extra eBay permission. If the Promote page asks for it, run
> `tools/ebay_consent.py` again.

---

## 💵 Costs

- **AI identification:** about **1.4-1.5¢ per card** on Gemini Flash. A 150-card stack is
  about $2.
- **eBay:** normal selling fees. Promoted Listings charge only the ad rate you pick, and
  only when a promoted card sells.
- **Cloudinary, compsapi.com and sold-comps.com free tiers, pokemontcg.io, optcgapi.com:** free.

---

## 🛠 Troubleshooting

| Problem | Fix |
|---|---|
| Page says "CardFlow is not set up yet" | Fill in the `.env` values it lists, then refresh |
| `No module named 'requests'` (or similar) | You're on a different Python. Use `start.bat`/`start.sh`, or activate the venv first |
| `invalid_scope` or 401 errors from eBay | Run `tools/ebay_consent.py` again |
| "Missing fulfillment policy ID" | Run `tools/ebay_setup.py` |
| Cards don't appear while scanning | Watcher not started, wrong folder in the sidebar, or the scanner is saving somewhere else |
| Fronts and backs swapped | A sheet was dropped: **Drop queued images** and rescan the cards after it |
| Intake stopped mid-stack | Card cap reached: publish and clear, or raise the cap in the sidebar |
| "Gemini/OpenAI is out of credit" | Add credit with the banner's link, then **Retry** |
| A listing failed with an eBay error | The error stays on screen with eBay's reason. Fix the card and publish it again |
| No photos on listings | Check the Cloudinary name and that the preset is **Unsigned** |
| A card was identified wrong | Edit the title. Year, specifics and description follow it on publish |

---

## ⚙️ Configuration reference

Everything lives in `.env`. See [.env.example](.env.example) for the full list with comments.
The ones people usually change:

| Setting | Default | What it does |
|---|---|---|
| `VISION_PROVIDER` | `gemini` | `gemini` or `openai` |
| `SCAN_INBOX_DIR` | `C:\Scans\CardScans` | Folder the scanner saves to |
| `MAX_CARDS_PER_SESSION` | `150` | Card cap before intake pauses |
| `SCAN_WORKERS` | `3` | Cards identified at the same time |
| `AUCTION_UNDER` | `50` | Cards priced below this start as auctions (`0` = never) |
| `AUCTION_DURATION` | `DAYS_7` | `DAYS_1`, `3`, `5`, `7` or `10` |
| `AUCTION_MIN_START` | `0.99` | Lowest opening bid you'll accept |
| `AUCTION_BOXED_FROM` | `15` | Auctions for cards worth this or more list with boxed shipping |
| `RELIST_PRICE_CUT_PCT` | `20` | How much lower a no-bid auction reopens when relisted |
| `STALE_AFTER_DAYS` | `21` | Repricer: days unsold at a price before a listing counts as sitting. Sitting listings are never raised, only cut |
| `STALE_CUT_PCT` | `15` | Repricer: how much a sitting listing is cut (more if comps say lower) |
| `STALE_AUCTION_AFTER_DAYS` | `45` | Repricer: days unsold before a listing is suggested for auction (pre-ticked under `AUCTION_UNDER`) |
| `RELIST_LOOKBACK_DAYS` | `30` | How far back the Ended Auctions page looks (max 60) |
| `UNPAID_AFTER_DAYS` | `4` | Days without payment before a sale counts as unpaid |
| `WEBHOOK_URL` | `http://127.0.0.1:3000/enqueue` | Where new listings are sent (blank = off) |
| `WEBHOOK_MIN_PRICE` | `20` | Listings at this price or more are sent |
| `COLLX_UNDER` | `0` | Cards priced below this skip eBay and go to the CollX pile (`0` = off) |
| `CDP_TEMPLATE_PATH` | `config/cdp_template.csv` | Card Dealer Pro's import template, for exact export columns |
| `MIN_OFFER_RATIO` | `0.20` | Best Offers below this share of price are auto-declined |
| `CHEAP_ASKS_UNDER` | `15` | Skip the paid sold search when most live copies ask under this (`0` = never) |
| `SAVED_SALES_MAX_AGE_DAYS` | `30` | Repricer and Promote reuse saved sales up to this old instead of spending a search |
| `SOLDCOMPS_REAL_OFFERS_FROM` | `40` | sold-comps.com only: look up real accepted-offer prices on cards asking this much or more; can use a second search (`0` = off) |
| `SOLDCOMPS_OFFER_MODE` | `include` | Count accepted Best Offers as comps: `include`, `exclude`, `prefer` |
| `MIN_COMPS_FOR_CONFIDENCE` | `3` | Fewer comps than this flags NEEDS PRICE REVIEW |
| `ASK_TO_SOLD_FACTOR` | `1.0` | Multiplier for asking-price estimates (set by `calibrate_prices.py`) |

---

## 🧑‍💻 For developers

```
CardFlow.py              main page: live intake, review, publishing
pages/1_Repricer.py      reprice live listings, convert to auction
pages/2_Promote.py       promoted listings and stale-listing suggestions
pages/5_Webhooks.py      send live listings to a local webhook
config/settings.py       every .env setting, with defaults
core/                    scan watcher, pairing, session persistence, batch pipeline
services/                AI identification, pricing sources, card lookups, eBay APIs
utils/                   text cleanup, persistent notices, .env writer
tools/                   setup tools, pricing tools and offline tests
data/                    your local data (git-ignored) + shipped parallel checklists
```

**Tests** run offline. They make no API calls and spend no credit:

```bash
python tools/test_scan_pipeline.py
python tools/test_app_ui.py
python tools/test_publish.py
python tools/test_titles_and_auctions.py
python tools/test_aspects.py
python tools/test_non_sport.py
python tools/test_onepiece.py
python tools/test_repricer.py
python tools/test_webhook.py
```

`tools/eval_titles.py` scores the identifier against titles you corrected by hand. It
makes real AI calls (one per card per model), so it costs money.

Pull requests welcome. Keep tests offline, and never commit `.env` or anything in `data/`
except `parallels.json` and `parallel_refs/`.

---

## 📄 License

[MIT](LICENSE). Use it, change it, share it.

CardFlow is not affiliated with eBay, Google, OpenAI, Topps, Panini, Bandai, The Pokémon
Company or ESCO. You're responsible for your own listings and API usage.
