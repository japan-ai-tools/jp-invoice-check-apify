# JP Invoice Check — Japanese qualified invoice checker for AI agents (MCP)

Checks a Japanese qualified invoice (適格請求書) before you or your agent send or accept it.

- **You give:** the invoice as JSON (issuer, date, buyer, lines, totals per tax rate). Or links to PDF invoices: see [Check a PDF invoice](#check-a-pdf-invoice).
- **You get:** `ok` true or false, and for each problem a code, the field and what to fix, in English and Japanese.
- **Price:** $0.002 per invoice checked ($2.00 per 1,000). A normal run also has two tiny platform events (start $0.00005, each result row $0.00001) and Apify's machine time. See [What you pay](#what-you-pay).
- **How to use it:** as a normal Apify run (Console, API or schedule). A direct MCP connection to this Actor is offered only when this page shows a **Server** tab: see [Connect](#connect-mcp-streamable-http).
- **Try it:** press Start with the sample already in the input (one check, $0.002). Or empty the list: the built-in sample is not charged as a check.

## What you pay

- **Per invoice checked:** $0.002. Errors, the built-in sample and the other tools are not charged as a check.
- **Normal run, on top of that:** the two platform events in the Pricing tab (Actor start $0.00005 once per run at up to 1 GB of memory, and $0.00001 per result row) and the machine time of the run, which Apify bills to your account. Example: 1,000 invoices in one run cost $2.00 plus about $0.01, plus machine time. Our own test run with the built-in sample took about 1 second; at 1 GB that is a small fraction of the price of one check at Apify's listed compute price ($0.20 per GB-hour on the Free and Starter plans when we wrote this).
- **MCP connection:** what Apify bills depends on how the server is hosted. Apify shows the type on the Actor page under Features. If you see no type there, use a normal run instead. *Single-tenant:* the server runs in your account, and Apify bills its machine time while it is awake, also during the wait after your last call and also when you only used the free tools. For a single invoice this can cost more than the check itself. *Multi-tenant:* you pay only for the checks.

## What it checks

- the six items the National Tax Agency requires (issuer name + registration number, date, description with reduced-rate marks, total per tax rate, tax per tax rate, buyer name)
- consumption tax rounded **once per invoice per rate**, not per line. Summing per-line rounded tax is a common agent mistake; the checker returns it as a named error (code, field, English and Japanese message)
- the tax rates 10%, 8% and, for food and drink delivered from 2027-04-01 to 2029-03-31, **1%**. A 1% line dated outside that period is an error; an 8% line inside it is a warning, because a few things stay at 8%: subscribed newspapers, a few contracts and mail orders made before 2027, and returns of earlier sales
- the format and check digit of the registration number (T + 13 digits). It does not look up whether the number is currently registered: for that, use the National Tax Agency site (https://www.invoice-kohyo.nta.go.jp/)

Deterministic, no AI model. The invoice is not sent to any outside service. (A normal run keeps input and results in your own Apify storage; see Network.)

## Check a PDF invoice

Put links in `pdfUrls`, one invoice per PDF:

```json
{"pdfUrls": ["https://raw.githubusercontent.com/japan-ai-tools/jp-invoice-check-apify/main/samples/invoice-wrong-tax.pdf"], "invoices": []}
```

This link is our own made-up sample with one wrong tax amount, so you can try it as it is. The PDF is downloaded and read, then goes through the same check. The result also has `read` (every field that was read, in the same shape as `invoices`), `reading` (`sure`, the reasons if not, the grand total on the page, the number of pages) and `file`.

- **It does not guess.** The lines and tax that were read are added up and compared with the grand total printed on the page. If they differ, or no item table is found, you get `E_INPUT` with the reason and what was read, no verdict, and no check is charged. Correct `read` and send it in `invoices`.
- **What it reads:** PDFs that hold text, made by invoicing software, Excel or a browser. Scans, photos and PDFs with a password are refused and not charged.
- **How we tested it:** 102 made-up invoices: 7 page layouts from a browser, 4 Excel styles and 1 drawn directly, with 10%, 8% and 1%, with and without lines, prices with and without tax, up to 60 lines over 3 pages, and errors put in on purpose. After fixing what we found, all 102 came out as expected, and a scan, a locked PDF and a file that is no PDF were refused. Your supplier's layout may be different, so look at `read` the first time.
- **Names inside a logo or a stamp** are pictures, so they cannot be read. The message for a missing name or date says so.
- Up to 100 PDFs per run, 15 MB and 20 pages each. One takes about 1 to 3 seconds. If the run's time limit comes close, the PDFs left over come back as not read and are not charged. Share links of Google Drive, Dropbox and OneDrive are not accepted: those sites do not allow automatic downloads. Send such a file, or one that is not public, as `data:application/pdf;base64,...`.

## Connect (MCP, streamable HTTP)

On Apify, the MCP connection works only when this Actor's page shows a **Server** tab (Apify's server interface, formerly called Standby mode). If you see that tab, take the server URL from it (the MCP endpoint is at the path `/mcp`) and use it with your Apify API token, in any MCP client that supports remote servers.

If there is no Server tab, the connection is switched off on Apify and there is no URL to connect to. Use a normal run instead (next section), or run the earlier open-source MCP server on your own machine (see [Run it yourself for free](#run-it-yourself-for-free)).

Tools of the MCP server:

| Tool | What it does | Charged |
|---|---|---|
| `jp_invoice_check` | Full check of one invoice (`role`: `issue` for invoices you send, `receive` for a supplier's; both give the same result here) | yes, event `invoice-checked` |
| `jp_invoice_tax` | Tax for one rate (10, 8 or 1) on one invoice (floor / half_up / ceil, exclusive / inclusive) | no |
| `jp_invoice_registration_number` | Normalize and check a registration number | no |
| `jp_invoice_checker_info` | Version and sha256 of the checking code | no |

We charge only for successful `jp_invoice_check` calls. Errors and the other tools have no charge from us. Whether Apify also bills machine time for the connection depends on how the server is hosted (see [What you pay](#what-you-pay)).

## Run it as a normal Actor run (batch)

Put invoices in the `invoices` input (JSON list) and start a normal run from Console, the API or a schedule.
Each invoice becomes one dataset item with `ok`, the named errors and warnings (English and Japanese), and the checker version.
With no invoices and no PDF links, one built-in sample is checked and **not charged** (this is also what Apify's daily test runs). Its result has `sample: true` and a `note` that says it is not your invoice.
The field name must be exactly `invoices`. If that field is empty and your invoice seems to be somewhere else (for example in `invoice` or `data`, or directly as the input), the run stops, says where to put it, and no check is charged. This cannot catch every case, so always look at `sample` in the result.
Each checked invoice from your input is one `invoice-checked` event ($2.00 / 1,000). Apify also bills its own small start and result events and the platform usage of the run to your account. If Apify moves the run to another server, or you resurrect it, the invoices are not charged a second time. To check other invoices, start a new run: a resurrected run whose input was changed stops with an error and charges nothing new.

An invoice that cannot be read (for example, a line item has no amount) gets a result with the code `E_INPUT` that says what to fix. It is not charged as a check, and the other invoices are still checked. A required item that is missing, such as the date, the buyer or the total for a rate, is a finding of the check (for example `E_DATE_MISSING`), so that invoice is charged. Two `totals` rows for the same rate also give `E_INPUT`: put one row per rate. If `invoices` is not a list of invoice objects (or one such object), or none of them can be read, the run fails and no check is charged.

`rate` is `10`, `8` or `1`; use `0` for a line outside the tax (非課税・不課税). `date` can be a day (`2027-04-05`), a month (`2027年4月分`) or a period (`{"from": "2027-04-01", "to": "2027-04-30"}`).

Example result item (shortened):

```json
{"ok": false, "errors": [{"level": "error", "code": "E_TAX_MISMATCH", "field": "totals[10].tax", "message": "10% tax 205 does not match: expected 199 (floor), 200 (half_up), 200 (ceil).", "message_ja": "10%の税額 205 が合いません。正しくは 199(floor), 200(half_up), 200(ceil)。"}], "warnings": [], "index": 1, "sample": false}
```

## Run it yourself for free

An earlier version of the checker (0.2.x, rates 10% and 8% only) is open source (MIT): https://github.com/japan-ai-tools/jp-invoice-check

```
pip install jp-invoice-check        # stdio MCP server: jp-invoice-check
python -m jpinvoice.http_server     # MCP over HTTP on 127.0.0.1:8765/mcp (from the GitHub source)
```

## Network

Two kinds of connections are made. First, the links you put in `pdfUrls` are downloaded, without any key or cookie; links into private networks are refused. Second, Apify's own API is called, only from inside the Apify run (`ACTOR_RUN_ID` / `APIFY_TOKEN`). In every case, the charge call after a checked invoice (https://docs.apify.com/api/v2/post-charge-run) sends the event name, the count (1 for an MCP call; the number of checked invoices for a normal run) and Apify's request id, never the invoice. A normal run also reads your input from, and writes the results and a short note of what was charged to, your own Apify storage (key-value store and dataset). Results can hold values from the invoice, such as amounts and the registration number (for a PDF, everything that was read), and stay there for as long as your Apify plan keeps them. The run log holds only counts and, if a run fails, the error, without the contents of the invoice. No other site is contacted.

## Limits

- PDFs with text can be read in a normal run (`pdfUrls`), not over the MCP connection. Scans and images cannot be read; pass the fields as JSON.
- It checks full qualified invoices (適格請求書) only. A simplified one (適格簡易請求書, the kind shops, restaurants and taxis give, often without a buyer name) comes back as `E_BUYER_MISSING`, so do not send those.
- It does not check a grand total in JSON (for a PDF, the grand total is used to test the reading). An extra field such as `grand_total` is ignored without a message.
- It does not decide whether an item really is food or drink, or whether 8% is right for it. It checks the rate you give against the date.
- It is a checking tool, not tax advice. Rules: National Tax Agency leaflet on qualified invoices (https://www.nta.go.jp/publication/pamph/shohi/shohizei_11.pdf) and its Q&A on the 1% rate (https://www.nta.go.jp/taxes/shiraberu/zeimokubetsu/shohi/keigenzeiritsu/pdf/0026011-135-03.pdf).

---

## 日本語

AIエージェントが請求書を出す前・受け取る前に、適格請求書の記載事項6つと「税率ごとに1回」の端数処理を検査する道具です。Apify のふつうの実行で使えます。MCP でつなぐ形は、この Actor のページに Server のタブが出ている時だけ使えます(出ていない時は、ふつうの実行を使ってください)。品目ごとに丸めた税を足す誤りを、名前つきで返します。登録番号は形と検査用数字だけを確かめます(登録の有無は照会しません)。

- PDFの請求書は `pdfUrls` にリンクを入れます。文字の入ったPDFだけで、スキャンや写真は読めません。読んだ金額の合計がPDFの合計と合わない時は、判定せず、検査の代金もかかりません。読み取った中身は `read` に出ます
- 課金されるのは `jp_invoice_check` が成功したときだけ(イベント名 `invoice-checked`)。ほかの道具とエラーに、うちの代金はかかりません。ふつうの実行では、別に、開始と結果の小さな代金(Pricing の表にあります)と、Apify の機械の使用料がお客さまにかかります。MCP でつなぐ時は、サーバーがお客さまのアカウントで動く形(Single-tenant)なら、最後に使ってからしばらく動いている間の使用料もかかります。くわしくは上の What you pay
- 2027年4月1日から2029年3月31日までの飲食料品の税率1%も読みます(品物が飲食料品かどうかは決めません)
- 前の版(0.2.x。10%と8%だけ)は GitHub と PyPI で無料(MIT)。自分のPCで動かせます
- 税の助言ではありません
