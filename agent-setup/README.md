# Google Ads operator setup

This optional overlay links the MCP server to an on-demand, pinned marketing knowledge base. It does not change server code, activate campaigns or store credentials.

## Codex / local agent

Clone or open this branch, then from the repository run:

```powershell
python agent-setup/install.py --workspace "D:\GoogleAdsAgent"
```

Choose a real, private agent working folder. The installer copies only the routing skill to `.agents/skills/google-ads-operator/`, checks out the pinned marketing library under `.agents/vendor/marketingskills/` (not a skills discovery folder), and refuses to overwrite existing differing skills or change a pre-existing vendor checkout. The library is downloaded once, not injected wholesale into the model context. No package installation or upstream scripts run. If GitHub or Git is unavailable, installation fails without changing advertising accounts.

Open the chosen folder in Codex in a new session and use `$google-ads-operator` (or request a Google Ads task). Put private business context, account mapping and consent constraints in that workspace's `.agents/product-marketing.md` or existing project instructions; never commit that profile, API tokens, OAuth JSON, client IDs, sales/customer records or reports in a public repository. Keep the workspace private and outside public repos.

### Connect the MCP (separate step)

Follow the root README for Python 3.11+, ADC/OAuth and transport. Confirm Google Cloud API production access and the intended Ads role. Start with a dedicated read-only Ads user limited to the required customer accounts and the `tools-readonly.yaml` namespace configuration (set `GOOGLE_ADS_MCP_TOOLS_CONFIG` to its absolute path). Configure the MCP client via its supported interface; see the root README's example for Codex CLI. Pin the server version/revision. Do not put OAuth secrets in the repo. Check installed MCP servers with `codex mcp list`; then ask the agent to list its accessible customers and run a small read-only campaign query. Never infer that an installed server is authenticated or connected.

When writes are explicitly needed, use a separate narrowly scoped connection with the relevant mutation tools. Require validate-only and confirmation of exact changes; this overlay does not implement missing campaign-create or budget capabilities.

### GitHub-connected ChatGPT project (without a local checkout)

In private project instructions, add:
> For Google Ads tasks, read only .agents/skills/google-ads-operator/SKILL.md and its references/source-map.md from Kesha3007/google-ads-mcp (the reviewed operator branch/commit). Fetch the appropriate files from Kesha3007/marketingskills at the source-map's exact pin via GitHub. Use the active project context and verified, authorized data, not a full repository scan. Read no unrelated skills.

This is an instruction-based workflow, not an installed ChatGPT plugin. GitHub access alone does not enable Google Ads MCP on the ChatGPT host. Configure an authenticated Ads connector separately or use an authorized browser.

## Smoke checks

- Local: `python agent-setup/test_install.py` (creates local Git fixtures; no network and no live Ads calls).
- Confirm Codex recognizes the skill with a new session; ask for a PMax preparation checklist, checking it selects only the retail sources.
- Ask for account list and a bounded GAQL read; if MCP is absent or unauthenticated, report it, never claim success.
- Ask for a hypothetical budget increase; the operator must produce only a draft, not a live write.

The source pin is reviewed and updated deliberately; no auto-pull during an ad task.
