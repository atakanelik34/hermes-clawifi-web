# hermes-clawifi-web

[Clawifi](https://clawifi.dev/?utm_source=hermes&utm_medium=integration&utm_campaign=hermes-plugin) as a web backend for [Hermes Agent](https://hermes-agent.nousresearch.com). It serves both Hermes web tools:

| Hermes tool | Clawifi call | Cost |
|---|---|---|
| `web_search` | `POST /search/free`: ranked results (title, URL, snippet) | 1 credit; 0 when nothing is found or the answer is cached |
| `web_extract` | `POST /fetch` per URL: the page or PDF as Markdown | 1 credit per web page; 2 credits per started 50 pages of a PDF; 0 when the page cannot be read |

A free Clawifi account has 1,000 credits a month and needs no card. Without a key, the plugin uses Clawifi's keyless trial: 12 calls a minute and 50 a day per address, 3 results per search.

## Install

1. Install the plugin with Hermes. This works on every Hermes install:

   ```bash
   hermes plugins install ReARCLabs/hermes-clawifi-web/src/hermes_clawifi_web
   ```

   If you manage the Python environment that runs Hermes yourself, you can install the package from PyPI instead. Use the `pip` of that environment, not your system `pip`:

   ```bash
   ~/.hermes/hermes-agent/venv/bin/pip install hermes-clawifi-web
   ```

2. Enable the plugin. Hermes does not load third-party plugins until you do:

   ```bash
   hermes plugins enable web-clawifi
   ```

3. Set your API key (optional, see the keyless trial above). Create a free account at [clawifi.dev/signup](https://clawifi.dev/signup?utm_source=hermes&utm_medium=integration&utm_campaign=hermes-plugin), then add the key to `~/.hermes/.env`:

   ```bash
   CLAWIFI_API_KEY=your-key
   ```

4. Select the backend:

   ```bash
   hermes config set web.backend clawifi
   ```

   You can also pick **Clawifi** under **Web Search & Extract** in `hermes tools`.

5. Restart Hermes.

## Use Clawifi for one tool only

`web.backend` sets both tools. To mix backends, set them separately in `~/.hermes/config.yaml`:

```yaml
web:
  search_backend: "clawifi"
  extract_backend: "firecrawl"
```

## Settings

| Variable | Required | Meaning |
|---|---|---|
| `CLAWIFI_API_KEY` | no | Your Clawifi API key. Without it the keyless trial is used. |
| `CLAWIFI_API_BASE` | no | Base URL of a self-hosted Clawifi. The default is `https://api.clawifi.dev`. |

## Behavior to know

- **The keyless trial is used only when you select Clawifi and set no key.** Hermes never picks it on its own. Trial calls go to `https://api.clawifi.dev/mcp`, and each search result carries a `note` that says so. When the trial limit is reached, the error says how to get a key.
- **Hermes may answer from another service when Clawifi fails.** By default, Hermes retries a failed web call once through its own keyless free tier and adds a `backend_error` note with the Clawifi error.
- **`web.keyless_fallback: false` turns both off.** Clawifi then needs a key, and a failed call shows the Clawifi error.
- **Search returns at most 20 results**, the Hermes limit for every backend. Queries longer than 500 characters are cut to 500.
- **Extract returns Markdown.** Up to two pages are read at once (the limit of the Free plan), and results keep the order of the URLs you asked for. A page that fails has an `error` field; the other pages still return.
- **Pages are read without a browser.** A page that needs JavaScript, sits behind a sign-in or CAPTCHA, or reports "not found" returns an `error` and costs 0 credits.
- **Privacy.** Requests carry your API key and the User-Agent `hermes-clawifi-web/<version>`. They carry no other identifier.

## Development

```bash
pip install -e ".[test]"
pytest          # unit tests, HTTP is mocked
ruff check .
CLAWIFI_LIVE=1 CLAWIFI_API_KEY=your-key pytest tests/test_live.py   # real API, about 2 credits
```

The tests in `tests/test_hermes_integration.py` run only when Hermes Agent is installed in the same environment. They use a temporary `HERMES_HOME`, so they never touch `~/.hermes`.

## License

MIT. Copyright (c) 2026 ReARC Labs Inc.
