# Catalogues

Two collectors read a catalogue you write yourself. Copy the example, edit it, and the collector picks it up at the
next start (`SP_TILLS_FILE` and `SP_DEMAND_FILE` point elsewhere if you prefer). A missing file means "nothing to
check"; a broken one is logged and treated as empty. `config/tills.json` and `config/demand.json` are in
`.gitignore`, so your own stay out of git.

```bash
cp config/tills.example.json config/tills.json
cp config/demand.example.json config/demand.json
```

## `tills.json`: can each product still take a payment?

The `till` collector walks each payment path once a day **without paying**. Each product's `slug` must match a
project on the tracker; archived projects are skipped.

| Check `kind` | Fields | Passes when |
|---|---|---|
| `page` | `name`, `url`, `contains` (strings), `scripts` (strings in the page's own scripts), `hint` | 200, every string present, and every Stripe payment link on the page answers 200 |
| `json` | `name`, `url`, `keys`, `on_sale`, `hint` | 200 and every key present and not empty. When the `on_sale` key is false the till is "not on sale yet", not broken |
| `request` | `name`, `url`, `expect` (status), `method` (POST), `json` or `form`, `headers`, `says`, `csrf`, `hint` | the product refuses the request with `expect` (and `says` in the body). `csrf` names a hidden form field to copy from the page fetched before |
| `webhook` | `url` | Stripe's webhook refuses an unsigned event with 400 (503 means its signing secret is not set) |

Rules: nothing that pays, creates a Stripe object, signs anyone up, stores a lead or sends an email. Only add a POST
when the product's own code shows it stops before Stripe. Put any address that would really start a payment or send
an email in `never_post`: the collector refuses to post there.

## `demand.json`: who is asking for what you sell?

Once a week the `demand` collector searches Hacker News (Algolia's free API, last 7 days) for each phrase, keeps the
threads that read like a request, and asks the Ask page's model (`SP_CHAT_PROVIDERS`) which are real demand and for
a helpful draft reply. Nothing is ever posted.

| Field | What |
|---|---|
| `slug`, `product`, `url` | The project and how to name and link it |
| `sells` | One line: what it does and for whom (the model reads it) |
| `phrases` | Words that mean someone wants it; a phrase with a space is searched as a quoted phrase |
| `advice` | Something genuinely useful to say to the asker, product or not |
| `pitch` | The one line that mentions the product, used only where it truly answers |
