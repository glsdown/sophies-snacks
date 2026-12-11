# Sophie's Snacks (baby-food-app-take2)

A UK baby-snack comparison site. `README.md` is the spec and is kept current: update it when behaviour changes. The Developer Guide section covers running, Terraform and deploying.

## Working rules

- Do not commit without explicitly being asked to.
- Keep answers succinct.
- Do not jump ahead - check on progress regularly.

## Data rules

- **Never infer data.** A missing field is `null` (or `"unknown"` for vegetarian/vegan). The only exceptions are the documented ones in the README's Key Rules, and any new exception goes in the README too.
- `data/raw/` is the audit trail and is never edited. Fix problems in a scraper's `normalise()` and re-normalise.
- Use `normalise_allergen` (in `scrapers/helpers.py`) for every allergen, so the site's exact-match filter has no duplicates.
- Hand-entered products go in `data/normalised/manual.json`, and the orchestrator forces `source: "manual"` on them.
- Don't circumvent bot protection: no header spoofing, and no solving or bypassing captchas. Blocked sites (Mamia, Hipp, Sainsbury's, Tesco) are entered by hand instead.

## Pipeline

scrape -> `data/raw` -> normalise -> `data/normalised` -> combine -> `data/all_products.json` -> `dedupe.py` -> `scorer.py` -> `site/products.json` -> static site (`site/index.html`).

- `scrapers/base.py`: `BaseScraper` (`scrape`, `normalise`, then the shared `normalise_products` step), `NormalisedProduct`.
- `scrapers/helpers.py`: parsing, allergen, category and text helpers.
- Run with `python3 orchestrator.py` (see `--help`: `-b BRAND`, `--renormalise`, `--combine-only`, `--list`, `--serve`).
- The orchestrator's `SCRAPERS` list decides which scrapers run.

## Site

- Plain HTML and vanilla JS with Bootstrap (Flatly and Darkly themes), no build step. Check that the page script still parses after editing, and test in a real browser where possible (Playwright with Chrome is installed).
- Filters are stored in the URL query string.
- Buttons use the `btn-neutral` class so they stay readable in both themes. Avoid `btn-outline-*`, which is dim in the dark theme.

## Infrastructure

- `terraform/` (S3, CloudFront, ACM, Route 53, $1 budget, tag `Project=sophies-snacks`) and `deploy.sh`.
- `terraform.tfvars` and the state file are git-ignored. Don't put the owner's email or other personal details in files that are committed or in requests to outside services.

## Gotchas

- Python 3.13. Use `python3 -I` when reading downloaded files.
- zsh: don't use `path` as a loop variable, because it overwrites `PATH`.
- macOS `sed -i` needs an empty-string argument (`sed -i ''`). Prefer the Edit tool.
- On Apple Silicon, Terraform needs an arm64 build (`TFENV_ARCH=arm64`).
- Put scratch files in the session scratchpad, not in the repo.
