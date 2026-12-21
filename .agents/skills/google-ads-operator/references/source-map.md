# On-demand marketing sources

Source: [Kesha3007/marketingskills](
https://github.com/Kesha3007/marketingskills), pinned commit `2b404cd682c02b008efc637e0eb2867c07b10a61` (review snapshot).
Local: workspace root `.agents/vendor/marketingskills/` (installed by agent-setup/install.py).
For GitHub-connected agents without the checkout: fetch each needed file from the repository at the pinned commit and exact relative path. Never silently switch to main. If a source is missing, flag the gap and use current official documentation where appropriate.

Use the minimal applicable route. Paths below are relative to the pinned marketing repository. Read linked follow-up files only when their detail is required; preserve their pinned ref.

| Task | Primary source | Additional sources (only as applicable) |
|---|---|---|
| PMax / Standard Shopping preparation or audit | `skills/ads/SKILL.md` | `skills/ads/references/audit-guardrails.md`; `skills/ads/references/google-ads-audit-checklist.md`; `skills/ad-creative/SKILL.md` for PMax assets |
| Search strategy / keywords / negatives | `skills/ads/SKILL.md` | `skills/ads/references/google-search-playbook.md` (B2B context, adapt for retail); `skills/ads/references/reading-google-ads-data.md`; `skills/ads/references/rsa-output-spec.md` for RSA |
| Quick daily/weekly report | `skills/ads/references/operating-check.md` | `skills/ads/references/reading-google-ads-data.md`; `skills/ads/references/audit-guardrails.md` before proposing changes |
| Creatives and copy | `skills/ad-creative/SKILL.md` | `skills/ad-creative/references/platform-specs.md`; current official Google specs for retail PMax |
| GA4/GTM, UTMs | `skills/analytics/SKILL.md` | `skills/analytics/references/gtm-implementation.md` |
| Purchase, calls, offline conversion delivery | `skills/conversion-tracking/SKILL.md` | `skills/conversion-tracking/references/ecommerce-platforms.md`; `skills/conversion-tracking/references/server-side.md` |
| CRM/UTM attribution, qualified leads and actual revenue | `skills/attribution/SKILL.md` | `skills/revops/SKILL.md`; `skills/ads/references/reading-google-ads-data.md` |
| A/B and incremental testing | `skills/ab-testing/SKILL.md` | `skills/ads/references/audit-guardrails.md` |
| Landing-page optimization | `skills/cro/SKILL.md` | `skills/ad-creative/SKILL.md` only if also drafting ads |
| Recurring agent work | `skills/marketing-loops/SKILL.md` | `skills/marketing-loops/references/loop-guardrails.md`; require separate schedule setup and explicit permission for changes |
| Establish or update shared product context | `skills/product-marketing/SKILL.md` | Save approved context privately, not in these public forks |
| Google Ads API/GAQL technical reference | `tools/integrations/google-ads.md` | Current Google developer docs; example CLI mutation commands are NOT authorized workflows |

Audit guardrails and reading-google-ads-data are mandatory for grading/reporting live performance. Any full retail audit must read audit guardrails before the ecommerce checklist. For an action-specific check, use only the relevant checklist sections as necessary. Marketing skills describe strategy; they do not grant account access or supply missing MCP operations.

Re-review changes against current Google Ads documentation before changing this pin. Do not auto-update the version on every run.
