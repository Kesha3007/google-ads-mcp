"""Offline tests: real v26 messages, mocked RPCs, no credentials or network."""

import asyncio
import json
import os
import unittest
from unittest.mock import patch

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from google.ads.googleads.client import GoogleAdsClient
from google.auth.credentials import AnonymousCredentials
from pydantic import ValidationError

from ads_mcp.config import ToolsConfig
from ads_mcp.coordinator import initialize_and_mount_tools
from ads_mcp.retail_campaign_plan import PMaxPlan, ShoppingPlan, build_operations
from ads_mcp.tools import campaigns as tools

CID = "1234567890"
MCC = "0987654321"
ID = "987"
COMMON = dict(
    name="Example retail",
    currency="CZK",
    daily_budget_micros=100_000_000,
    merchant_id=123,
    feed_label="CZ",
    location_ids=[1234],
    language_ids=[1021],
    final_url_suffix="utm_source=google&utm_medium=cpc&utm_campaign={campaignid}",
    item_ids=["one", "two"],
)
POLICY = dict(
    manager_id=MCC,
    currency="CZK",
    merchant_ids=[123],
    landing_domain="example.org",
    max_daily_budget_micros=200_000_000,
    max_enabled_daily_budget_micros=250_000_000,
    max_cpc_bid_micros=3_000_000,
    allow_activation=True,
)


def pmax(**changes):
    return PMaxPlan.model_validate(
        dict(
            COMMON,
            asset_group_name="Products",
            final_url="https://example.org/",
            bidding="MAXIMIZE_CONVERSIONS",
            goal_keys=["PURCHASE:WEBSITE"],
            feed_only=True,
        )
        | changes
    )


def shopping(**changes):
    return ShoppingPlan.model_validate(
        dict(COMMON, ad_group_name="Products", cpc_bid_micros=1_000_000) | changes
    )


class FakeService:
    """Only a mocked RPC service; proto-plus constructs all message objects."""

    def __init__(self, client, plan):
        self.client = client
        self.plan = plan
        self.calls = []
        self.created = False
        self.status = "PAUSED"
        self.currency = plan.currency
        self.actual_budget = plan.daily_budget_micros
        self.eligible = True
        self.wrong_geo = False
        self.other_budget = 0
        self.fail_validation = False
        self.bad_goal = False

    def row(self, value):
        return type(self.client.get_type("GoogleAdsRow", version="v26"))(value)

    def search(self, *, customer_id, query):
        assert customer_id == CID
        p = self.plan

        def campaign_row(
            id=ID,
            name=p.name,
            status=self.status,
            budget=self.actual_budget,
            merchant=p.merchant_id,
        ):
            return self.row(
                {
                    "campaign": {
                        "id": int(id),
                        "name": name,
                        "status": status,
                        "advertising_channel_type": (
                            "PERFORMANCE_MAX" if isinstance(p, PMaxPlan) else "SHOPPING"
                        ),
                        "shopping_setting": {
                            "merchant_id": merchant,
                            "feed_label": p.feed_label,
                        },
                        "geo_target_type_setting": {
                            "positive_geo_target_type": "PRESENCE"
                        },
                        "final_url_suffix": p.final_url_suffix,
                        "bidding_strategy_type": (
                            p.bidding if isinstance(p, PMaxPlan) else "MANUAL_CPC"
                        ),
                        "asset_automation_settings": [
                            {
                                "asset_automation_type": "FINAL_URL_EXPANSION_TEXT_ASSET_AUTOMATION",
                                "asset_automation_status": "OPTED_OUT",
                            },
                            {
                                "asset_automation_type": "TEXT_ASSET_AUTOMATION",
                                "asset_automation_status": "OPTED_OUT",
                            },
                        ],
                    },
                    "campaign_budget": {
                        "resource_name": f"customers/{CID}/campaignBudgets/{id}",
                        "amount_micros": budget,
                        "period": "DAILY",
                        "explicitly_shared": False,
                    },
                }
            )

        if "FROM customer_conversion_goal" in query:
            return [
                self.row(
                    {
                        "customer_conversion_goal": {
                            "category": "PURCHASE",
                            "origin": "WEBSITE",
                        }
                    }
                ),
                self.row(
                    {
                        "customer_conversion_goal": {
                            "category": "ADD_TO_CART",
                            "origin": "WEBSITE",
                        }
                    }
                ),
            ]
        if "FROM customer" in query:
            return [
                self.row(
                    {
                        "customer": {
                            "id": int(CID),
                            "currency_code": self.currency,
                            "manager": False,
                        }
                    }
                )
            ]
        if "FROM shopping_product" in query:
            return [
                self.row(
                    {
                        "shopping_product": {
                            "item_id": x,
                            "status": "ELIGIBLE" if self.eligible else "NOT_ELIGIBLE",
                            "channel": "ONLINE",
                        }
                    }
                )
                for x in ["one", "two"]
            ]
        if "FROM campaign_criterion" in query:
            return [
                self.row(
                    {
                        "campaign_criterion": {
                            "type_": "LOCATION",
                            "status": "ENABLED",
                            "negative": False,
                            "location": {
                                "geo_target_constant": "geoTargetConstants/"
                                + ("9999" if self.wrong_geo else "1234")
                            },
                        }
                    }
                ),
                self.row(
                    {
                        "campaign_criterion": {
                            "type_": "LANGUAGE",
                            "status": "ENABLED",
                            "negative": False,
                            "language": {"language_constant": "languageConstants/1021"},
                        }
                    }
                ),
            ]
        if "FROM ad_group_criterion" in query:
            group = f"customers/{CID}/adGroups/1"
            root = f"customers/{CID}/adGroupCriteria/1~2"
            root_type = "UNIT" if p.all_products else "SUBDIVISION"
            rows = [
                self.row(
                    {
                        "ad_group_criterion": {
                            "ad_group": group,
                            "status": "ENABLED",
                            "cpc_bid_micros": p.cpc_bid_micros if p.all_products else 0,
                            "listing_group": {"type_": root_type},
                        }
                    }
                )
            ]
            if not p.all_products:
                rows += [
                    self.row(
                        {
                            "ad_group_criterion": {
                                "ad_group": group,
                                "status": "ENABLED",
                                "cpc_bid_micros": p.cpc_bid_micros,
                                "listing_group": {
                                    "type_": "UNIT",
                                    "parent_ad_group_criterion": root,
                                    "case_value": {"product_item_id": {"value": x}},
                                },
                            }
                        }
                    )
                    for x in p.item_ids
                ]
                rows.append(
                    self.row(
                        {
                            "ad_group_criterion": {
                                "ad_group": group,
                                "status": "ENABLED",
                                "negative": True,
                                "listing_group": {
                                    "type_": "UNIT",
                                    "parent_ad_group_criterion": root,
                                    "case_value": {"product_item_id": {}},
                                },
                            }
                        }
                    )
                )
            return rows
        if "FROM asset_group_listing_group_filter" in query:
            root = f"customers/{CID}/assetGroupListingGroupFilters/1~2"
            group = f"customers/{CID}/assetGroups/1"
            return [
                self.row(
                    {
                        "asset_group_listing_group_filter": {
                            "asset_group": group,
                            "type_": "SUBDIVISION",
                            "listing_source": "SHOPPING",
                        }
                    }
                ),
                *[
                    self.row(
                        {
                            "asset_group_listing_group_filter": {
                                "asset_group": group,
                                "type_": "UNIT_INCLUDED",
                                "listing_source": "SHOPPING",
                                "parent_listing_group_filter": root,
                                "case_value": {"product_item_id": {"value": x}},
                            }
                        }
                    )
                    for x in p.item_ids
                ],
                self.row(
                    {
                        "asset_group_listing_group_filter": {
                            "asset_group": group,
                            "type_": "UNIT_EXCLUDED",
                            "listing_source": "SHOPPING",
                            "parent_listing_group_filter": root,
                            "case_value": {"product_item_id": {}},
                        }
                    }
                ),
            ]
        if "FROM asset_group " in query:
            return [
                self.row(
                    {
                        "asset_group": {
                            "name": p.asset_group_name,
                            "status": "ENABLED",
                            "final_urls": [p.final_url],
                        }
                    }
                )
            ]
        if "FROM conversion_goal_campaign_config" in query:
            return [
                self.row(
                    {
                        "conversion_goal_campaign_config": {
                            "goal_config_level": "CAMPAIGN"
                        }
                    }
                )
            ]
        if "FROM campaign_conversion_goal" in query:
            return [
                self.row(
                    {
                        "campaign_conversion_goal": {
                            "category": "ADD_TO_CART" if self.bad_goal else "PURCHASE",
                            "origin": "WEBSITE",
                            "biddable": True,
                        }
                    }
                )
            ]
        if "FROM campaign" in query:
            if "campaign.status = 'ENABLED'" in query:
                return (
                    [
                        campaign_row(
                            id="777",
                            name="Other",
                            status="ENABLED",
                            budget=self.other_budget,
                            merchant=456,
                        )
                    ]
                    if self.other_budget
                    else []
                )
            return [campaign_row()] if self.created else []
        raise AssertionError(query)

    def mutate(self, *, request, retry, timeout):
        self.calls.append(request)
        assert (
            request.customer_id == CID
            and request.partial_failure is False
            and retry is None
        )
        if request.validate_only:
            if self.fail_validation:
                raise RuntimeError("validation failed")
            return None
        campaign_op = [
            o.campaign_operation
            for o in request.mutate_operations
            if o._pb.WhichOneof("operation") == "campaign_operation"
        ][0]
        if campaign_op._pb.WhichOneof("operation") == "create":
            assert campaign_op.create.status.name == "PAUSED"
            self.created = True
            return type(self.client.get_type("MutateGoogleAdsResponse", version="v26"))(
                {
                    "mutate_operation_responses": [
                        {
                            "campaign_budget_result": {
                                "resource_name": f"customers/{CID}/campaignBudgets/123"
                            }
                        },
                        {
                            "campaign_result": {
                                "resource_name": f"customers/{CID}/campaigns/{ID}"
                            }
                        },
                    ]
                }
            )
        self.status = campaign_op.update.status.name
        return type(self.client.get_type("MutateGoogleAdsResponse", version="v26"))()


class TestRetailCampaigns(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = GoogleAdsClient(
            credentials=AnonymousCredentials(), use_proto_plus=True, version="v26"
        )

    def setUp(self):
        tools._PENDING.clear()
        tools._CREATED.clear()
        self.env = patch.dict(
            os.environ, {tools.POLICY_ENV: json.dumps({CID: POLICY})}, clear=False
        )
        self.env.start()
        self.addCleanup(self.env.stop)
        self.plan = pmax()
        self.service = FakeService(self.client, self.plan)
        self.addCleanup(patch.stopall)
        patch.object(tools.utils, "is_remote_oauth_mode", return_value=False).start()
        patch.object(
            tools.utils, "get_googleads_client", return_value=self.client
        ).start()
        patch.object(self.client, "get_service", return_value=self.service).start()

    def propose(self):
        result = json.loads(tools.create_retail_pmax(CID, self.plan, MCC))
        self.assertEqual(result["status"], "PROPOSED")
        self.assertTrue(self.service.calls[-1].validate_only)
        return result["checksum"]

    def create(self):
        checksum = self.propose()
        result = json.loads(
            tools.create_retail_pmax(CID, self.plan, MCC, False, checksum)
        )
        self.assertEqual(result["status"], "COMMITTED")
        self.assertEqual(result["observed_campaign_status"], "PAUSED")
        self.assertFalse(self.service.calls[-1].validate_only)

    def launch(self, validate=True, checksum=None, ready=True):
        return json.loads(
            tools.set_retail_campaign_status(
                CID,
                ID,
                "ENABLED",
                "CZK",
                self.plan.daily_budget_micros,
                readiness_reviewed=ready,
                login_customer_id=MCC,
                validate_only=validate,
                checksum=checksum,
            )
        )

    def test_real_proto_requests_feed_only_custom_assets_and_shopping(self):
        custom = pmax(
            feed_only=False,
            headlines=["A", "B", "C"],
            long_headlines=["Long"],
            descriptions=["X", "Y"],
            business_name="Brand",
            existing_assets={
                "MARKETING_IMAGE": [1],
                "SQUARE_MARKETING_IMAGE": [2],
                "LOGO": [3],
            },
        )
        for plan in [
            self.plan,
            custom,
            shopping(),
            shopping(all_products=True, item_ids=[]),
            pmax(all_products=True, item_ids=[]),
        ]:
            ops = build_operations(
                CID, plan, ["PURCHASE:WEBSITE", "ADD_TO_CART:WEBSITE"]
            )
            typ = type(self.client.get_type("MutateOperation", version="v26"))
            parsed = [typ(o) for o in ops]
            for op in parsed:
                self.assertTrue(type(op).pb(op).SerializeToString())
            self.assertEqual(parsed[1].campaign_operation.create.status.name, "PAUSED")
            self.assertFalse(
                parsed[0].campaign_budget_operation.create.explicitly_shared
            )
            if isinstance(plan, PMaxPlan):
                self.assertEqual(
                    parsed[1].campaign_operation.create._pb.WhichOneof(
                        "campaign_bidding_strategy"
                    ),
                    "maximize_conversions",
                )
                target = [
                    x.asset_group_listing_group_filter_operation.create
                    for x in parsed
                    if x._pb.WhichOneof("operation")
                    == "asset_group_listing_group_filter_operation"
                ]
                if not plan.all_products:
                    self.assertEqual(target[-1].type_.name, "UNIT_EXCLUDED")
                    self.assertEqual(
                        target[-1].case_value._pb.WhichOneof("dimension"),
                        "product_item_id",
                    )
            else:
                self.assertEqual(
                    parsed[1].campaign_operation.create._pb.WhichOneof(
                        "campaign_bidding_strategy"
                    ),
                    "manual_cpc",
                )
                ads = [
                    x.ad_group_ad_operation.create.ad
                    for x in parsed
                    if x._pb.WhichOneof("operation") == "ad_group_ad_operation"
                ]
                self.assertTrue(ads[0]._pb.HasField("shopping_product_ad"))

    def test_scope_validators(self):
        for kwargs in (
            dict(location_ids=[]),
            dict(item_ids=[]),
            dict(item_ids=["one", "one"]),
            dict(all_products=True),
            dict(name="x' OR"),
            dict(final_url_suffix="utm_source=google"),
            dict(feed_only=False),
            dict(final_url="http://example.org"),
        ):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValidationError):
                pmax(**kwargs)

    def test_default_off_and_explicit_readonly_config(self):
        self.assertFalse(ToolsConfig().is_namespace_enabled("campaigns"))
        self.assertFalse(
            ToolsConfig.load("ads_mcp/tools_config.yaml").is_namespace_enabled(
                "campaigns"
            )
        )
        self.assertFalse(
            ToolsConfig({"namespaces": {"search": True}}).is_namespace_enabled(
                "campaigns"
            )
        )
        self.assertTrue(
            ToolsConfig({"namespaces": {"campaigns": True}}).is_namespace_enabled(
                "campaigns"
            )
        )

    def test_mount_opt_in(self):
        async def run():
            parent = FastMCP("Test")
            with patch(
                "ads_mcp.config.ToolsConfig.load",
                return_value=ToolsConfig({"namespaces": {"campaigns": True}}),
            ):
                initialize_and_mount_tools(parent)
            names = {t.name for t in await parent.list_tools()}
            self.assertEqual(
                names,
                {
                    "campaigns_create_retail_pmax",
                    "campaigns_create_standard_shopping",
                    "campaigns_set_retail_campaign_status",
                },
            )

        asyncio.run(run())

    def test_missing_policy_and_manager(self):
        with patch.dict(os.environ, {tools.POLICY_ENV: "{}"}):
            with self.assertRaises(ToolError):
                self.propose()
        with self.assertRaises(ToolError):
            tools.create_retail_pmax(CID, self.plan, "1111111111")
        self.assertFalse(self.service.calls)

    def test_currency_budget_wrong_feed_no_mutate(self):
        for plan in (
            pmax(currency="UAH"),
            pmax(daily_budget_micros=300_000_000),
            pmax(merchant_id=456),
            pmax(final_url="https://other.org/"),
        ):
            with self.assertRaises(ToolError):
                tools.create_retail_pmax(CID, plan, MCC)
        self.service.eligible = False
        with self.assertRaises(ToolError):
            self.propose()
        self.assertFalse(self.service.calls)

    def test_propose_commit_and_duplicate(self):
        self.create()
        self.assertEqual(
            [r.validate_only for r in self.service.calls], [True, True, False]
        )
        with self.assertRaises(ToolError):
            self.propose()

    def test_missing_wrong_stale_and_changed_checksum(self):
        with self.assertRaises(ToolError):
            tools.create_retail_pmax(CID, self.plan, MCC, False, None)
        checksum = self.propose()
        for plan, code in [
            (pmax(daily_budget_micros=101_000_000), checksum),
            (self.plan, "0" * 64),
        ]:
            with self.assertRaises(ToolError):
                tools.create_retail_pmax(CID, plan, MCC, False, code)
        tools._PENDING.clear()
        with self.assertRaises(ToolError):
            tools.create_retail_pmax(CID, self.plan, MCC, False, checksum)
        self.assertTrue(all(c.validate_only for c in self.service.calls))

    def test_validation_error_no_proposal(self):
        self.service.fail_validation = True
        with self.assertRaises(ToolError):
            self.propose()
        self.assertFalse(tools._PENDING)

    def test_activation_separate_preflight_and_confirmation(self):
        self.create()
        proposal = self.launch()
        self.assertEqual(proposal["status"], "PROPOSED")
        self.assertEqual(self.service.status, "PAUSED")
        result = self.launch(False, proposal["checksum"])
        self.assertEqual(result["observed_campaign_status"], "ENABLED")

    def test_activation_requires_optin_readiness_budget_scope_and_current_goals(self):
        self.create()
        with self.assertRaises(ToolError):
            self.launch(ready=False)
        with patch.dict(
            os.environ,
            {tools.POLICY_ENV: json.dumps({CID: POLICY | {"allow_activation": False}})},
        ):
            with self.assertRaises(ToolError):
                self.launch()
        self.service.wrong_geo = True
        with self.assertRaises(ToolError):
            self.launch()
        self.service.wrong_geo = False
        self.service.bad_goal = True
        with self.assertRaises(ToolError):
            self.launch()
        self.service.bad_goal = False
        self.service.other_budget = 200_000_000
        with self.assertRaises(ToolError):
            self.launch()
        self.service.other_budget = 0
        proposal = self.launch()
        self.service.actual_budget += 1
        with self.assertRaises(ToolError):
            self.launch(False, proposal["checksum"])
        self.assertEqual(self.service.status, "PAUSED")

    def test_shopping_create_launch_and_pause(self):
        self.plan = shopping()
        self.service.plan = self.plan
        proposal = json.loads(tools.create_standard_shopping(CID, self.plan, MCC))
        result = json.loads(
            tools.create_standard_shopping(
                CID, self.plan, MCC, False, proposal["checksum"]
            )
        )
        self.assertEqual(result["observed_campaign_status"], "PAUSED")
        proposal = self.launch()
        self.assertEqual(
            self.launch(False, proposal["checksum"])["observed_campaign_status"],
            "ENABLED",
        )

        def pause(validate=True, checksum=None):
            return json.loads(
                tools.set_retail_campaign_status(
                    CID,
                    ID,
                    "PAUSED",
                    "CZK",
                    self.plan.daily_budget_micros,
                    login_customer_id=MCC,
                    validate_only=validate,
                    checksum=checksum,
                )
            )

        proposal = pause()
        self.assertEqual(
            pause(False, proposal["checksum"])["observed_campaign_status"], "PAUSED"
        )

    def test_restart_blocks_status_and_ambiguous_create_needs_read(self):
        self.create()
        tools._CREATED.clear()
        with self.assertRaises(ToolError):
            self.launch()


if __name__ == "__main__":
    unittest.main()
