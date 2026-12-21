# Retail campaign operator (experimental, opt-in)

This fork adds **local stdio only** tools for creating and enabling retail
Performance Max and Standard Shopping without a browser. This is not part of the
published upstream 0.0.7 package. No live deployment or account access is needed
to run the offline tests.

## Tools

| Tool | Scope |
|---|---|
| `campaigns_create_retail_pmax` | Atomically create a PAUSED campaign, independent average daily budget, presence-based location/radius and language targeting, UTM suffix, campaign-specific category/origin conversion goals, exactly one asset group, optional custom text and existing image/brand/video asset IDs, and a product filter tree. |
| `campaigns_create_standard_shopping` | Atomically create PAUSED Standard Shopping with manual CPC, independent budget, location/language targeting, UTM suffix, one product ad group, ad and listing-group tree. |
| `campaigns_set_retail_campaign_status` | Separate, approved enable/pause for campaigns created by the same MCP server process. Checks current settings and account-level average daily budget sum before activation. |

Explicit all-product targeting or selected Merchant offer IDs (up to 50) are
supported. All other items are excluded when using an item-ID partition. PMax
supports opt-in feed-only mode; it is not a substitute for a complete creative
bundle. For custom PMax, required counts are checked; upload image/logo/video
assets separately through a reviewed workflow, then provide their existing
customer-local IDs. The builder creates text assets atomically. Google validates
image types, aspect ratios, policy compliance and field compatibility. No
Merchant Center account linkage or product feed changes are performed.

The code uses the v26 SDK, with v26-specific asset automation settings to turn
off URL expansion and text customization. Campaign-level conversion overrides
use only live customer goal pairs; the tool never changes account-level
conversion goals or conversion actions. Validate proper primary conversions,
deduplication, real values and freight/landing pages before approving activation.

## Setup (owner approval required)

Keep the existing read-only server running for analysis until the write
configuration and its limits have been approved. Install **the reviewed commit
of this fork**, not the original PyPI package. Preserve the working ADC file,
project, authentication, and MCC. Only change the server package revision and
tool config after approval. Example:

```powershell
pipx run --spec "git+https://github.com/Kesha3007/google-ads-mcp.git@REVIEWED_COMMIT_SHA" google-ads-mcp
```

Do not publish account/customer IDs, credentials, actual domain/limits, or
configuration containing business data into the public repository. Store the
following in a private workspace or owner-controlled environment instead.

Set `GOOGLE_ADS_MCP_TOOLS_CONFIG` to an absolute path to a private YAML file:

```yaml
namespaces:
  customers: true
  search: true
  metadata: true
  labels: false
  assets: false
  criteria: false
  campaigns: true
```

The existing/default config stays read-only for new tools (campaigns is opt-in).
Ordinary upstream writes like assets need their own approval if separately
enabled; they are not constrained by the new retail policy.

Set `GOOGLE_ADS_MCP_RETAIL_POLICY` to a private JSON value in the MCP server
environment. Illustrative values only; select the actual account, currency,
Merchant Center IDs, landing domain, per-campaign maximum, enabled-account
aggregate budget and bid limit with the account owner. Values are integer
micros, e.g. 100 currency units = 100,000,000 micros.

```json
{
  "1234567890": {
    "manager_id": "0987654321",
    "currency": "CZK",
    "merchant_ids": [123],
    "landing_domain": "example.org",
    "max_daily_budget_micros": 100000000,
    "max_enabled_daily_budget_micros": 150000000,
    "max_cpc_bid_micros": 2000000,
    "allow_activation": false
  }
}
```

Do not turn on `allow_activation` until the owner explicitly approves the
activation policy. Google Ads API's budget is an **average** daily budget,
not a hard per-day spending limit. The sum guard only observes configured
enabled-campaign daily budgets at the time of the request; campaign total
budgets or indeterminate values block activation. Simultaneous edits via a
different process/UI can race these checks; do not run concurrent writers.

## Procedure

1. Use read tools for customer, metrics, conversion actions and goals,
   Merchant product status, geo IDs, language IDs, and account currency.
2. Apply the relevant marketing skill and get exact plan approval. Check the
   desired product offer IDs, feed label, actual shipping geography, account
   currency and conversion goals. The `shopping_product` account-level reports
   can lag and do not fully replace Merchant Center's diagnostics.
3. Call create with `validate_only=true`. The API validates the actual atomic
   request (no partial failures); display the returned full plan and checksum.
4. After explicit user consent, call with exactly the same parameters,
   `validate_only=false` and that checksum. Validation is rerun immediately
   before commit; the resulting campaign is PAUSED. Read-back verifies status.
5. Make a separate activation proposal with the exact campaign ID, observed
   currency/budget, `readiness_reviewed=true`, and `status="ENABLED"`.
   Present all settings and the after-launch enabled-account budget total;
   explicitly obtain the user's consent again before confirming. Do not
   interpret generated checksum or the readiness flag as human approval.
6. Check observed status and serving/eligibility after the mutation. If a
   mutation result is ambiguous, inspect the account; never retry automatically.

The proposal checksum binds the serialized operation, live preflight snapshot
and policy; it is single-use and expires after 10 minutes in-process. The
namespace is disabled by default and requires a local allowlist/policy;
activation requires a separate explicit opt-in. Actual human approval must
be enforced by the AI host/operator. **A local policy readable/writable by the
same agent is not a security isolation boundary.** For least privilege use an
appropriately restricted Google Ads user and owner-controlled configuration.

## Intentional v1 limitations

- No live Google Ads validate-only or mutations have been tested from this
  development environment. Use a test account first, then validate-only with
  the actual production account. SDK serialization and mocked RPC tests do not
  establish live API compatibility or account eligibility.
- Creation and activation are separate. Do not switch the local agent during
  the sequence: proposals and created-campaign receipts are process-local;
  after a restart status writes fail closed rather than adopting arbitrary
  existing campaigns. Durable, owner-controlled receipts and approval records
  are a future improvement.
- No budget updates, deletion, arbitrary operations, MCC-wide mutations, or
  automatic optimization based on metrics. Pause/enable is limited to
  same-process-created campaigns. No arbitrary existing campaign takeover.
- Activation verifies campaign scope, average daily budget, geographic and
  language criteria, item filter tree, PMax conversion goal and URL settings,
  and eligible feed products; it does not replace creative/landing/shipping/
  billing/policy review. It cannot guarantee actual impressions or conversion
  quality. It checks product overlap against other enabled retail campaigns;
  unknown or overlapping scopes sharing a merchant/feed are blocked. Separate
  explicit item-ID partitions are supported when both campaigns are known in
  the current process.
- API validate-only is not permission to incur spend. Even with Explorer
  access, production calls are subject to actual account permissions/quotas.

Offline smoke tests (no ADC required):
```text
python -m unittest tests.tools.retail_campaigns_test -v
```

Official technical references:
- https://developers.google.com/google-ads/api/performance-max/retail
- https://developers.google.com/google-ads/api/performance-max/create-campaign
- https://developers.google.com/google-ads/api/performance-max/asset-requirements
- https://developers.google.com/google-ads/api/samples/add-performance-max-retail-campaign
- https://developers.google.com/google-ads/api/samples/add-shopping-product-ad
- https://developers.google.com/google-ads/api/samples/add-shopping-product-listing-group-tree
- https://developers.google.com/google-ads/api/docs/api-policy/access-levels
