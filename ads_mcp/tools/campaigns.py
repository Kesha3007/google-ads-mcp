"""Opt-in, local-only retail campaign creation and activation.

The model cannot submit arbitrary Google Ads mutate operations. All create
requests are PAUSED, and status changes only apply to campaigns created by this
server process. The host must obtain explicit human approval for every commit.
"""

import json
import os
import re
import threading
import time
from typing import Literal
from urllib.parse import urlsplit

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from ads_mcp import propose_and_confirm as pac, utils
from ads_mcp.mcp_header_interceptor import MCPHeaderInterceptor
from ads_mcp.retail_campaign_plan import (
    PMaxPlan,
    ShoppingPlan,
    RetailPlan,
    StrictModel,
    build_operations,
)

campaigns_mcp = FastMCP("campaigns")
POLICY_ENV = "GOOGLE_ADS_MCP_RETAIL_POLICY"
PROPOSAL_TTL_SECONDS = 600
_LOCK = threading.RLock()
# Local process only. No secrets or live account identifiers in the repository.
_PENDING: dict[str, float] = {}
_CREATED: dict[tuple[str, str], PMaxPlan | ShoppingPlan] = {}


class AccountPolicy(StrictModel):
    manager_id: str = Field(pattern=r"^[0-9]{10}$")
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    merchant_ids: list[int] = Field(min_length=1)
    landing_domain: str = Field(pattern=r"^[a-z0-9][a-z0-9.-]+[a-z0-9]$")
    max_daily_budget_micros: int = Field(gt=0, le=10**12)
    max_enabled_daily_budget_micros: int = Field(gt=0, le=10**12)
    max_cpc_bid_micros: int = Field(gt=0, le=10**12)
    allow_activation: bool = False


def _account_id(value):
    raw = str(value)
    if not re.fullmatch(r"(?:[0-9]{10}|[0-9]{3}-[0-9]{3}-[0-9]{4})", raw):
        raise ToolError("Expected a 10-digit customer ID")
    return raw.replace("-", "")


def _policy(customer_id):
    if utils.is_remote_oauth_mode():
        raise ToolError("Retail campaign tools support local stdio only")
    try:
        raw = json.loads(os.environ.get(POLICY_ENV, "{}"))
        return AccountPolicy.model_validate(raw[customer_id])
    except (ValueError, KeyError, TypeError) as exc:
        raise ToolError(
            "Retail writes disabled: configure the private per-account policy"
        ) from exc


def _rows(service, customer_id, query):
    return list(service.search(customer_id=customer_id, query=query))


def _connect(customer_id, login_customer_id):
    cid = _account_id(customer_id)
    policy = _policy(cid)
    if (
        login_customer_id is not None
        and _account_id(login_customer_id) != policy.manager_id
    ):
        raise ToolError("Manager does not match local policy")
    client = utils.get_googleads_client(login_customer_id=policy.manager_id)
    service = client.get_service(
        "GoogleAdsService", version="v26", interceptors=[MCPHeaderInterceptor()]
    )
    rows = _rows(
        service,
        cid,
        "SELECT customer.id, customer.currency_code, customer.manager FROM customer",
    )
    if len(rows) != 1 or str(rows[0].customer.id) != cid or rows[0].customer.manager:
        raise ToolError("Expected the exact non-manager advertising account")
    if rows[0].customer.currency_code != policy.currency:
        raise ToolError("Actual account currency differs from policy")
    return cid, policy, client, service


def _check_plan(policy, plan):
    if plan.currency != policy.currency or plan.merchant_id not in policy.merchant_ids:
        raise ToolError("Currency or Merchant Center account not authorized")
    if plan.daily_budget_micros > min(
        policy.max_daily_budget_micros, policy.max_enabled_daily_budget_micros
    ):
        raise ToolError("Daily budget exceeds local policy")
    if (
        isinstance(plan, ShoppingPlan)
        and plan.cpc_bid_micros > policy.max_cpc_bid_micros
    ):
        raise ToolError("CPC exceeds local policy")
    if isinstance(plan, PMaxPlan):
        if urlsplit(plan.final_url).hostname != policy.landing_domain:
            raise ToolError("Final URL must match the authorized domain exactly")


def _eligible_products(service, cid, plan):
    # Account-level ShoppingProduct is live Google Ads data, not Merchant API.
    # Google notes status can lag; shipping, price and site must also be reviewed.
    rows = _rows(
        service,
        cid,
        "SELECT shopping_product.item_id, shopping_product.status, shopping_product.channel "
        "FROM shopping_product "
        f"WHERE shopping_product.merchant_center_id = {plan.merchant_id} "
        f"AND shopping_product.feed_label = '{plan.feed_label}' LIMIT 1001",
    )
    if len(rows) > 1000:
        raise ToolError("Catalog too large for bounded v1 preflight")
    eligible = {
        r.shopping_product.item_id
        for r in rows
        if r.shopping_product.status.name == "ELIGIBLE"
        and r.shopping_product.channel.name == "ONLINE"
    }
    if not eligible or (plan.item_ids and not set(plan.item_ids) <= eligible):
        raise ToolError(
            "No eligible online products or selected item IDs not eligible in this feed"
        )
    if plan.all_products:
        # Explicitly selected entire feed; do not require every item eligible,
        # but require a confirmed eligible inventory.
        return sorted(eligible)
    return sorted(plan.item_ids)


def _customer_goals(service, cid):
    rows = _rows(
        service,
        cid,
        "SELECT customer_conversion_goal.category, customer_conversion_goal.origin "
        "FROM customer_conversion_goal",
    )
    return sorted(
        {
            f"{r.customer_conversion_goal.category.name}:{r.customer_conversion_goal.origin.name}"
            for r in rows
        }
    )


def _mutate(client, service, cid, operations, validate_only):
    typ = type(client.get_type("MutateOperation", version="v26"))
    request = client.get_type("MutateGoogleAdsRequest", version="v26")
    request.customer_id = cid
    request.validate_only = validate_only
    request.partial_failure = False
    request.mutate_operations.extend(typ(op) for op in operations)
    # Never automatically retry an ambiguous write.
    return service.mutate(request=request, retry=None, timeout=90)


def _confirm(
    *,
    cid,
    policy,
    client,
    service,
    label,
    operations,
    snapshot,
    items,
    validate_only,
    checksum,
    on_commit,
):
    payload = {
        "operation": label,
        "policy": policy.model_dump(mode="json"),
        "operations": operations,
        "snapshot": snapshot,
    }
    digest = pac.compute_checksum(cid, payload)
    now = time.monotonic()
    for key, expiry in list(_PENDING.items()):
        if expiry < now:
            _PENDING.pop(key, None)
    if validate_only:
        result = pac.propose_and_confirm(
            customer_id=cid,
            validate_only=True,
            checksum=None,
            operation_payload=payload,
            change_items=items,
            validate_fn=lambda: _mutate(client, service, cid, operations, True),
            commit_fn=lambda: "",
            error_prefix="Google Ads validation failed",
        )
        _PENDING[digest] = time.monotonic() + PROPOSAL_TTL_SECONDS
        return result
    if pac.verify_checksum(cid, payload, checksum):
        raise ToolError("Missing, mismatched or stale proposal; validate again")
    if _PENDING.pop(digest, 0) < now:
        raise ToolError(
            "Proposal absent, already used, expired, or server restarted; validate again"
        )

    # Repeat live API validation before the actual commit. Consumed proposals
    # cannot replay after an error or uncertain RPC outcome.
    def commit():
        _mutate(client, service, cid, operations, True)
        result = _mutate(client, service, cid, operations, False)
        return on_commit(result)

    return pac.propose_and_confirm(
        customer_id=cid,
        validate_only=False,
        checksum=checksum,
        operation_payload=payload,
        change_items=items,
        commit_fn=commit,
        error_prefix="Commit failed or outcome unknown; inspect account before retrying",
    )


def _create(customer_id, login_customer_id, plan, validate_only, checksum):
    with _LOCK:
        cid, policy, client, service = _connect(customer_id, login_customer_id)
        _check_plan(policy, plan)
        rows = _rows(
            service,
            cid,
            "SELECT campaign.id, campaign.name FROM campaign "
            f"WHERE campaign.name = '{plan.name}' AND campaign.status != 'REMOVED'",
        )
        if rows:
            raise ToolError(
                "Campaign name already exists; inspect it instead of creating a duplicate"
            )
        products = _eligible_products(service, cid, plan)
        goals = _customer_goals(service, cid) if isinstance(plan, PMaxPlan) else None
        try:
            operations = build_operations(cid, plan, goals)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc
        snapshot = {
            "plan": plan.model_dump(mode="json"),
            "eligible_item_ids": products,
            "available_goals": goals,
        }
        items = pac.build_change_items(
            "CREATE",
            "Retail campaign",
            plan.name,
            {
                "customer_id": cid,
                "login_customer_id": policy.manager_id,
                "status": "PAUSED",
                "advertising_channel_type": (
                    "PERFORMANCE_MAX" if isinstance(plan, PMaxPlan) else "SHOPPING"
                ),
                "average_daily_budget_micros": plan.daily_budget_micros,
                "currency": plan.currency,
                "plan": plan.model_dump(mode="json"),
                "eligible_product_count": len(products),
                "operation_count": len(operations),
                "warning": "No serving until separately approved activation; average budget is not a per-day spending cap.",
            },
        )

        def on_commit(result):
            name = result.mutate_operation_responses[1].campaign_result.resource_name
            match = re.fullmatch(rf"customers/{cid}/campaigns/([0-9]+)", name)
            if not match:
                raise ToolError(
                    "Unexpected create response; inspect account before retrying"
                )
            _CREATED[(cid, match.group(1))] = plan.model_copy(deep=True)
            return _observed_status(
                service,
                cid,
                match.group(1),
                "PAUSED",
                policy.currency,
                plan.daily_budget_micros,
                name,
            )

        return _confirm(
            cid=cid,
            policy=policy,
            client=client,
            service=service,
            label="create_retail",
            operations=operations,
            snapshot=snapshot,
            items=items,
            validate_only=validate_only,
            checksum=checksum,
            on_commit=on_commit,
        )


@campaigns_mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=False
    )
)
def create_retail_pmax(
    customer_id: str,
    plan: PMaxPlan,
    login_customer_id: str | None = None,
    validate_only: bool = True,
    checksum: str | None = None,
) -> str:
    """Create one PAUSED retail PMax with an independent daily budget, targeting,
    explicit conversion goal overrides, one asset group, and product filters.
    Provide approved existing brand/image IDs and texts or explicit feed_only.
    First validate, show the entire proposal, then commit only on explicit user
    approval of those exact parameters. No campaign starts serving.
    """
    return _create(customer_id, login_customer_id, plan, validate_only, checksum)


@campaigns_mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=False
    )
)
def create_standard_shopping(
    customer_id: str,
    plan: ShoppingPlan,
    login_customer_id: str | None = None,
    validate_only: bool = True,
    checksum: str | None = None,
) -> str:
    """Create PAUSED manual-CPC Standard Shopping campaign with independent
    daily budget, one product ad group/ad and approved product filters. No
    serving. Validate, show proposal and obtain explicit user approval before
    commit; pass identical parameters and checksum within 10 minutes.
    """
    return _create(customer_id, login_customer_id, plan, validate_only, checksum)


_CAMPAIGN_FIELDS = (
    "campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, "
    "campaign.shopping_setting.merchant_id, campaign.shopping_setting.feed_label, "
    "campaign.geo_target_type_setting.positive_geo_target_type, campaign.final_url_suffix, "
    "campaign.bidding_strategy_type, campaign.asset_automation_settings, "
    "campaign_budget.resource_name, campaign_budget.amount_micros, campaign_budget.period, campaign_budget.explicitly_shared"
)


def _campaign_snapshot(row):
    c, b = row.campaign, row.campaign_budget
    return {
        "id": str(c.id),
        "name": c.name,
        "status": c.status.name,
        "kind": c.advertising_channel_type.name,
        "merchant_id": c.shopping_setting.merchant_id,
        "feed_label": c.shopping_setting.feed_label,
        "presence": c.geo_target_type_setting.positive_geo_target_type.name,
        "final_url_suffix": c.final_url_suffix,
        "bidding": c.bidding_strategy_type.name,
        "automation": sorted(
            (x.asset_automation_type.name, x.asset_automation_status.name)
            for x in c.asset_automation_settings
        ),
        "budget": b.resource_name,
        "budget_micros": b.amount_micros,
        "budget_period": b.period.name,
        "shared": b.explicitly_shared,
    }


def _observed_status(service, cid, campaign_id, requested, currency, budget, resource):
    result = {
        "status": "COMMITTED_UNVERIFIED",
        "campaign_id": campaign_id,
        "resource_name": resource,
        "requested_campaign_status": requested,
        "currency": currency,
        "expected_average_daily_budget_micros": budget,
    }
    try:
        rows = _rows(
            service,
            cid,
            f"SELECT {_CAMPAIGN_FIELDS} FROM campaign WHERE campaign.id = {campaign_id}",
        )
        if len(rows) == 1:
            actual = _campaign_snapshot(rows[0])
            result["observed_campaign_status"] = actual["status"]
            result["observed_average_daily_budget_micros"] = actual["budget_micros"]
            if actual["status"] == requested and actual["budget_micros"] == budget:
                result["status"] = "COMMITTED"
    except Exception:
        # Mutation response already confirmed commit; never retry merely because
        # the follow-up read failed or is not yet consistent.
        pass
    if result["status"] != "COMMITTED":
        result["message"] = (
            "Mutation returned success but follow-up read is not verified. Inspect account; do not retry."
        )
    return json.dumps(result)


def _verify_targeting(service, cid, campaign_id, plan):
    rows = _rows(
        service,
        cid,
        "SELECT campaign_criterion.type, campaign_criterion.negative, campaign_criterion.status, "
        "campaign_criterion.location.geo_target_constant, campaign_criterion.language.language_constant, "
        "campaign_criterion.proximity.radius, campaign_criterion.proximity.radius_units, "
        "campaign_criterion.proximity.geo_point.latitude_in_micro_degrees, "
        "campaign_criterion.proximity.geo_point.longitude_in_micro_degrees "
        "FROM campaign_criterion "
        f"WHERE campaign.id = {campaign_id} AND campaign_criterion.status != 'REMOVED' "
        "AND campaign_criterion.type IN ('LOCATION','PROXIMITY','LANGUAGE')",
    )
    actual = []
    for row in rows:
        c = row.campaign_criterion
        if c.negative or c.status.name != "ENABLED":
            raise ToolError("Targeting differs from the created plan")
        if c.type_.name == "LOCATION":
            actual.append(("LOCATION", c.location.geo_target_constant))
        elif c.type_.name == "LANGUAGE":
            actual.append(("LANGUAGE", c.language.language_constant))
        elif c.type_.name == "PROXIMITY":
            p = c.proximity
            actual.append(
                (
                    "PROXIMITY",
                    p.geo_point.latitude_in_micro_degrees,
                    p.geo_point.longitude_in_micro_degrees,
                    p.radius,
                    p.radius_units.name,
                )
            )
    expected = [("LOCATION", f"geoTargetConstants/{x}") for x in plan.location_ids]
    expected.extend(("LANGUAGE", f"languageConstants/{x}") for x in plan.language_ids)
    if plan.radius:
        r = plan.radius
        expected.append(
            (
                "PROXIMITY",
                r.latitude_microdegrees,
                r.longitude_microdegrees,
                r.kilometers,
                "KILOMETERS",
            )
        )
    if sorted(actual) != sorted(expected):
        raise ToolError(
            "Live geographic/language targeting differs from the approved creation plan"
        )
    return sorted(actual)


def _verify_inventory(service, cid, campaign_id, plan):
    # Compare the actual tree, not just the stored intended IDs. V1 creates
    # precisely one group with a root and optional item-ID leaves.
    pmax = isinstance(plan, PMaxPlan)
    if pmax:
        rows = _rows(
            service,
            cid,
            "SELECT asset_group_listing_group_filter.asset_group, "
            "asset_group_listing_group_filter.type, asset_group_listing_group_filter.listing_source, "
            "asset_group_listing_group_filter.parent_listing_group_filter, "
            "asset_group_listing_group_filter.case_value.product_item_id.value "
            f"FROM asset_group_listing_group_filter WHERE campaign.id = {campaign_id}",
        )
        groups = {r.asset_group_listing_group_filter.asset_group for r in rows}
        actual = sorted(
            (
                r.asset_group_listing_group_filter.type_.name,
                bool(r.asset_group_listing_group_filter.parent_listing_group_filter),
                r.asset_group_listing_group_filter.case_value.product_item_id.value,
                r.asset_group_listing_group_filter.listing_source.name,
            )
            for r in rows
        )
        expected = [
            (
                "UNIT_INCLUDED" if plan.all_products else "SUBDIVISION",
                False,
                "",
                "SHOPPING",
            )
        ]
        if not plan.all_products:
            expected += [
                ("UNIT_INCLUDED", True, x, "SHOPPING") for x in plan.item_ids
            ] + [("UNIT_EXCLUDED", True, "", "SHOPPING")]
    else:
        rows = _rows(
            service,
            cid,
            "SELECT ad_group_criterion.ad_group, ad_group_criterion.negative, "
            "ad_group_criterion.status, ad_group_criterion.cpc_bid_micros, ad_group_criterion.listing_group.type, "
            "ad_group_criterion.listing_group.parent_ad_group_criterion, "
            "ad_group_criterion.listing_group.case_value.product_item_id.value "
            f"FROM ad_group_criterion WHERE campaign.id = {campaign_id} "
            "AND ad_group_criterion.type = 'LISTING_GROUP' AND ad_group_criterion.status != 'REMOVED'",
        )
        groups = {r.ad_group_criterion.ad_group for r in rows}
        actual = sorted(
            (
                r.ad_group_criterion.listing_group.type_.name,
                bool(r.ad_group_criterion.listing_group.parent_ad_group_criterion),
                r.ad_group_criterion.listing_group.case_value.product_item_id.value,
                r.ad_group_criterion.negative,
                r.ad_group_criterion.cpc_bid_micros,
                r.ad_group_criterion.status.name,
            )
            for r in rows
        )
        expected = [
            (
                "UNIT" if plan.all_products else "SUBDIVISION",
                False,
                "",
                False,
                plan.cpc_bid_micros if plan.all_products else 0,
                "ENABLED",
            )
        ]
        if not plan.all_products:
            expected += [
                ("UNIT", True, x, False, plan.cpc_bid_micros, "ENABLED")
                for x in plan.item_ids
            ] + [("UNIT", True, "", True, 0, "ENABLED")]
    if len(groups) != 1 or actual != sorted(expected):
        raise ToolError("Live product partition differs from the created plan")
    return actual


@campaigns_mcp.tool(
    annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=False
    )
)
def set_retail_campaign_status(
    customer_id: str,
    campaign_id: str,
    status: Literal["ENABLED", "PAUSED"],
    expected_currency: str,
    expected_daily_budget_micros: int,
    readiness_reviewed: bool = False,
    login_customer_id: str | None = None,
    validate_only: bool = True,
    checksum: str | None = None,
) -> str:
    """Enable/pause a campaign created by this same server process, not an
    arbitrary existing campaign. Activation requires owner policy opt-in,
    explicit readiness (conversion and Merchant site/shipping checks), exact
    current budget, targeting, products, conversion goals and a fresh user-
    approved proposal. No change to other campaigns or shared budgets.
    Average daily budget is not a hard daily spend cap.
    """
    if (
        status not in ("ENABLED", "PAUSED")
        or type(expected_daily_budget_micros) is not int
        or expected_daily_budget_micros <= 0
    ):
        raise ToolError("Invalid status or budget")
    if not re.fullmatch(r"[1-9][0-9]{0,18}", campaign_id):
        raise ToolError("Expected a positive campaign ID")
    with _LOCK:
        cid, policy, client, service = _connect(customer_id, login_customer_id)
        plan = _CREATED.get((cid, campaign_id))
        if plan is None:
            raise ToolError(
                "Only campaigns created in this server process can be activated/paused by this tool"
            )
        rows = _rows(
            service,
            cid,
            f"SELECT {_CAMPAIGN_FIELDS} FROM campaign WHERE campaign.id = {campaign_id}",
        )
        if len(rows) != 1:
            raise ToolError("Campaign not found")
        live = _campaign_snapshot(rows[0])
        if (
            live["name"] != plan.name
            or live["status"] not in ("PAUSED", "ENABLED")
            or expected_currency != policy.currency
            or live["budget_micros"] != expected_daily_budget_micros
        ):
            raise ToolError("Campaign identity, status or budget differs from expected")
        if live["status"] == status:
            raise ToolError("Already in requested status; no write needed")
        snapshot = {"campaign": live, "currency": policy.currency}
        if status == "ENABLED":
            if not policy.allow_activation or not readiness_reviewed:
                raise ToolError(
                    "Activation requires owner policy opt-in and readiness review"
                )
            _check_plan(policy, plan)
            if (
                live["shared"]
                or live["budget_period"] != "DAILY"
                or live["budget_micros"] != plan.daily_budget_micros
                or live["merchant_id"] != plan.merchant_id
                or live["feed_label"] != plan.feed_label
                or live["presence"] != "PRESENCE"
                or live["final_url_suffix"] != plan.final_url_suffix
                or live["bidding"]
                != (plan.bidding if isinstance(plan, PMaxPlan) else "MANUAL_CPC")
                or live["kind"]
                != ("PERFORMANCE_MAX" if isinstance(plan, PMaxPlan) else "SHOPPING")
            ):
                raise ToolError(
                    "Live budget, feed, type, URL suffix or geo mode changed"
                )
            snapshot["targeting"] = _verify_targeting(service, cid, campaign_id, plan)
            snapshot["product_tree"] = _verify_inventory(
                service, cid, campaign_id, plan
            )
            snapshot["eligible_item_ids"] = _eligible_products(service, cid, plan)
            if isinstance(plan, PMaxPlan):
                required_automation = {
                    ("FINAL_URL_EXPANSION_TEXT_ASSET_AUTOMATION", "OPTED_OUT"),
                    ("TEXT_ASSET_AUTOMATION", "OPTED_OUT"),
                }
                if not required_automation <= set(live["automation"]):
                    raise ToolError(
                        "PMax URL/text automation differs from approved plan"
                    )
                group_rows = _rows(
                    service,
                    cid,
                    "SELECT asset_group.final_urls, asset_group.status, asset_group.name, asset_group.final_url_suffix "
                    f"FROM asset_group WHERE campaign.id = {campaign_id} AND asset_group.status != 'REMOVED'",
                )
                if len(group_rows) != 1:
                    raise ToolError("Expected one live asset group")
                group = group_rows[0].asset_group
                if (
                    list(group.final_urls) != [plan.final_url]
                    or group.status.name != "ENABLED"
                    or group.name != plan.asset_group_name
                    or group.final_url_suffix not in ("", plan.final_url_suffix)
                ):
                    raise ToolError(
                        "Live asset group URL/status differs from approved plan"
                    )
                config_rows = _rows(
                    service,
                    cid,
                    "SELECT conversion_goal_campaign_config.goal_config_level, conversion_goal_campaign_config.custom_conversion_goal "
                    f"FROM conversion_goal_campaign_config WHERE campaign.id = {campaign_id}",
                )
                if (
                    len(config_rows) != 1
                    or config_rows[
                        0
                    ].conversion_goal_campaign_config.goal_config_level.name
                    != "CAMPAIGN"
                    or config_rows[
                        0
                    ].conversion_goal_campaign_config.custom_conversion_goal
                ):
                    raise ToolError(
                        "Expected campaign-level goals, without a custom goal"
                    )
                goal_rows = _rows(
                    service,
                    cid,
                    "SELECT campaign_conversion_goal.category, campaign_conversion_goal.origin, "
                    "campaign_conversion_goal.biddable FROM campaign_conversion_goal "
                    f"WHERE campaign.id = {campaign_id}",
                )
                goals = sorted(
                    f"{r.campaign_conversion_goal.category.name}:{r.campaign_conversion_goal.origin.name}"
                    for r in goal_rows
                    if r.campaign_conversion_goal.biddable
                )
                if goals != sorted(plan.goal_keys):
                    raise ToolError(
                        "PMax campaign conversion goals differ from the approved plan"
                    )
                snapshot["goals"] = goals
            active = _rows(
                service,
                cid,
                f"SELECT {_CAMPAIGN_FIELDS} FROM campaign WHERE campaign.status = 'ENABLED'",
            )
            budgets = {}
            active_ids = []
            for row in active:
                other = _campaign_snapshot(row)
                if (
                    other["budget_period"] != "DAILY"
                    or other["budget_micros"] <= 0
                    or not other["budget"]
                ):
                    raise ToolError("Cannot bound active average daily budgets")
                budgets[other["budget"]] = other["budget_micros"]
                active_ids.append(other["id"])
                if (
                    other["kind"] in ("PERFORMANCE_MAX", "SHOPPING")
                    and other["merchant_id"] == plan.merchant_id
                ):
                    # Unknown/overlapping feeds or products must be reviewed
                    # separately; allow disjoint item IDs only in known plans.
                    if (
                        not other["feed_label"]
                        or other["feed_label"] == plan.feed_label
                    ):
                        previous = _CREATED.get((cid, other["id"]))
                        if (
                            previous is None
                            or previous.all_products
                            or plan.all_products
                            or set(previous.item_ids) & set(plan.item_ids)
                        ):
                            raise ToolError(
                                "Potential overlap with enabled retail campaign; separate the inventory first"
                            )
                        _verify_inventory(service, cid, other["id"], previous)
            total = sum(budgets.values()) + live["budget_micros"]
            if total > policy.max_enabled_daily_budget_micros:
                raise ToolError(
                    "Account enabled average daily budgets exceed owner policy"
                )
            snapshot["enabled_ids"] = sorted(active_ids)
            snapshot["enabled_budgets_after_micros"] = total
        operation = {
            "campaign_operation": {
                "update": {
                    "resource_name": f"customers/{cid}/campaigns/{campaign_id}",
                    "status": status,
                },
                "update_mask": {"paths": ["status"]},
            }
        }
        items = pac.build_change_items(
            "UPDATE",
            "Retail campaign",
            plan.name,
            {"status": status, "current_settings": snapshot},
            {"status": live["status"]},
        )
        return _confirm(
            cid=cid,
            policy=policy,
            client=client,
            service=service,
            label="set_status",
            operations=[operation],
            snapshot=snapshot,
            items=items,
            validate_only=validate_only,
            checksum=checksum,
            on_commit=lambda result: _observed_status(
                service,
                cid,
                campaign_id,
                status,
                policy.currency,
                expected_daily_budget_micros,
                f"customers/{cid}/campaigns/{campaign_id}",
            ),
        )
