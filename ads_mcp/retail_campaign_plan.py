"""Narrow, offline-testable v26 retail campaign operation builder.

No network calls, credentials, or generic mutate input. Campaigns are always
created PAUSED; child resources are enabled so a separately approved campaign
status change is sufficient to start serving when Google deems them eligible.
"""

from typing import Literal
import re
from urllib.parse import parse_qs, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Radius(StrictModel):
    latitude_microdegrees: int = Field(ge=-90_000_000, le=90_000_000)
    longitude_microdegrees: int = Field(ge=-180_000_000, le=180_000_000)
    kilometers: float = Field(ge=1, le=500)


class RetailPlan(StrictModel):
    name: str = Field(min_length=1, max_length=100)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    daily_budget_micros: int = Field(gt=0, le=10**12)
    merchant_id: int = Field(gt=0, le=2**63 - 1)
    feed_label: str = Field(min_length=1, max_length=20, pattern=r"^[A-Z0-9_-]+$")
    location_ids: list[int] = Field(default_factory=list, max_length=30)
    radius: Radius | None = None
    language_ids: list[int] = Field(min_length=1, max_length=10)
    final_url_suffix: str = Field(min_length=1, max_length=2048)
    # Explicitly choose ALL or specify exact Merchant Center offer IDs.
    all_products: bool = False
    item_ids: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value):
        if (
            value != value.strip()
            or any(c in value for c in "'\\\n\r\t")
            or any(ord(c) < 32 for c in value)
        ):
            raise ValueError(
                "Name must be trimmed; quotes, backslashes and controls are not supported"
            )
        return value

    @field_validator("location_ids", "language_ids")
    @classmethod
    def positive_ids(cls, values):
        if any(not 0 < v < 2**63 for v in values) or len(set(values)) != len(values):
            raise ValueError("IDs must be positive and unique")
        return values

    @field_validator("item_ids")
    @classmethod
    def distinct_items(cls, values):
        if len(set(values)) != len(values) or any(
            not v or len(v) > 256 or v != v.strip() or any(ord(c) < 32 for c in v)
            for v in values
        ):
            raise ValueError(
                "Item IDs must be nonempty, trimmed, unique Merchant offer IDs"
            )
        return values

    @field_validator("final_url_suffix")
    @classmethod
    def valid_suffix(cls, value):
        if (
            value.startswith(("?", "&"))
            or "#" in value
            or any(c.isspace() for c in value)
        ):
            raise ValueError(
                "Use a final URL suffix, without leading ? or spaces/fragments"
            )
        params = parse_qs(value, keep_blank_values=True, strict_parsing=True)
        required = ("utm_source", "utm_medium", "utm_campaign")
        if any(len(params.get(k, [])) != 1 or not params[k][0] for k in required):
            raise ValueError(
                "Require one nonempty utm_source, utm_medium and utm_campaign"
            )
        return value

    @model_validator(mode="after")
    def explicit_scope(self):
        if not self.location_ids and not self.radius:
            raise ValueError("At least one approved location or proximity is required")
        if self.all_products == bool(self.item_ids):
            raise ValueError(
                "Choose exactly one of all_products=true or explicit item_ids"
            )
        return self


# Required min/max; brand assets are linked at the campaign level.
ASSET_COUNTS = {
    "HEADLINE": (3, 15),
    "LONG_HEADLINE": (1, 5),
    "DESCRIPTION": (2, 5),
    "MARKETING_IMAGE": (1, 20),
    "SQUARE_MARKETING_IMAGE": (1, 20),
    "BUSINESS_NAME": (1, 1),
    "LOGO": (1, 5),
    "LANDSCAPE_LOGO": (0, 4),
    "PORTRAIT_MARKETING_IMAGE": (0, 20),
    "YOUTUBE_VIDEO": (0, 5),
}
BRAND_TYPES = {"BUSINESS_NAME", "LOGO", "LANDSCAPE_LOGO"}


class PMaxPlan(RetailPlan):
    asset_group_name: str = Field(min_length=1, max_length=128)
    final_url: str
    bidding: Literal["MAXIMIZE_CONVERSIONS", "MAXIMIZE_CONVERSION_VALUE"]
    # Explicit category/origin pairs from live customer_conversion_goal rows.
    goal_keys: list[str] = Field(min_length=1, max_length=20)
    # Feed-only is a deliberate choice, not a silent fallback on missing images.
    feed_only: bool = False
    existing_assets: dict[str, list[int]] = Field(default_factory=dict)
    headlines: list[str] = Field(default_factory=list, max_length=15)
    long_headlines: list[str] = Field(default_factory=list, max_length=5)
    descriptions: list[str] = Field(default_factory=list, max_length=5)
    business_name: str | None = None

    @field_validator("final_url")
    @classmethod
    def secure_url(cls, value):
        p = urlsplit(value)
        if (
            p.scheme != "https"
            or not p.hostname
            or p.username
            or p.password
            or p.fragment
            or p.port not in (None, 443)
        ):
            raise ValueError(
                "Final URL must be HTTPS with no authentication, fragment or custom port"
            )
        return value

    @field_validator("goal_keys")
    @classmethod
    def unique_goals(cls, values):
        if len(set(values)) != len(values) or any(
            not re.fullmatch(r"[A-Z_]+:[A-Z_]+", x) for x in values
        ):
            raise ValueError("Expected unique CATEGORY:ORIGIN goal keys")
        return values

    @model_validator(mode="after")
    def valid_assets(self):
        text = self.text_assets()
        if self.feed_only:
            if text or self.existing_assets:
                raise ValueError("Feed-only cannot also specify custom assets")
            return self
        counts = {}
        for field, ids in self.existing_assets.items():
            if (
                field not in ASSET_COUNTS
                or len(set(ids)) != len(ids)
                or any(not 0 < i < 2**63 for i in ids)
            ):
                raise ValueError(
                    "Unsupported asset type or invalid/duplicate asset IDs"
                )
            counts[field] = len(ids)
        for field, values in text.items():
            limit = {
                "HEADLINE": 30,
                "LONG_HEADLINE": 90,
                "DESCRIPTION": 90,
                "BUSINESS_NAME": 25,
            }[field]
            if len(set(values)) != len(values) or any(
                not x.strip() or x != x.strip() or len(x) > limit for x in values
            ):
                raise ValueError(f"Invalid {field} text or length (max {limit})")
            counts[field] = counts.get(field, 0) + len(values)
        for field, (minimum, maximum) in ASSET_COUNTS.items():
            if not minimum <= counts.get(field, 0) <= maximum:
                raise ValueError(f"{field} requires {minimum}..{maximum} assets")
        if counts.get("LOGO", 0) + counts.get("LANDSCAPE_LOGO", 0) > 5:
            raise ValueError("At most five logos in total")
        return self

    def text_assets(self):
        return {
            k: v
            for k, v in {
                "HEADLINE": self.headlines,
                "LONG_HEADLINE": self.long_headlines,
                "DESCRIPTION": self.descriptions,
                "BUSINESS_NAME": [self.business_name] if self.business_name else [],
            }.items()
            if v
        }


class ShoppingPlan(RetailPlan):
    ad_group_name: str = Field(min_length=1, max_length=128)
    cpc_bid_micros: int = Field(gt=0, le=10**12)
    campaign_priority: Literal[0, 1, 2] = 0


def build_operations(
    customer_id: str,
    plan: PMaxPlan | ShoppingPlan,
    available_goals: list[str] | None = None,
) -> list[dict]:
    """Build a single ordered batch; never accepts arbitrary operations."""
    base = f"customers/{customer_id}"
    budget = f"{base}/campaignBudgets/-1"
    campaign = f"{base}/campaigns/-2"
    is_pmax = isinstance(plan, PMaxPlan)
    shopping = {
        "merchant_id": plan.merchant_id,
        "feed_label": plan.feed_label,
        "enable_local": False,
    }
    settings = {
        "resource_name": campaign,
        "name": plan.name,
        "status": "PAUSED",
        "campaign_budget": budget,
        "advertising_channel_type": "PERFORMANCE_MAX" if is_pmax else "SHOPPING",
        "shopping_setting": shopping,
        "geo_target_type_setting": {"positive_geo_target_type": "PRESENCE"},
        "final_url_suffix": plan.final_url_suffix,
        "contains_eu_political_advertising": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING",
    }
    if is_pmax:
        settings["brand_guidelines_enabled"] = True
        settings[plan.bidding.lower()] = {}
        settings["asset_automation_settings"] = [
            {
                "asset_automation_type": "FINAL_URL_EXPANSION_TEXT_ASSET_AUTOMATION",
                "asset_automation_status": "OPTED_OUT",
            },
            {
                "asset_automation_type": "TEXT_ASSET_AUTOMATION",
                "asset_automation_status": "OPTED_OUT",
            },
        ]
    else:
        settings["manual_cpc"] = {}
        shopping["campaign_priority"] = plan.campaign_priority
    ops = []

    def create(kind, data):
        ops.append({kind + "_operation": {"create": data}})

    create(
        "campaign_budget",
        {
            "resource_name": budget,
            "name": plan.name + " | budget",
            "amount_micros": plan.daily_budget_micros,
            "explicitly_shared": False,
            "period": "DAILY",
            "delivery_method": "STANDARD",
        },
    )
    create("campaign", settings)
    for location in plan.location_ids:
        create(
            "campaign_criterion",
            {
                "campaign": campaign,
                "location": {"geo_target_constant": f"geoTargetConstants/{location}"},
            },
        )
    if plan.radius:
        r = plan.radius
        create(
            "campaign_criterion",
            {
                "campaign": campaign,
                "proximity": {
                    "radius": r.kilometers,
                    "radius_units": "KILOMETERS",
                    "geo_point": {
                        "latitude_in_micro_degrees": r.latitude_microdegrees,
                        "longitude_in_micro_degrees": r.longitude_microdegrees,
                    },
                },
            },
        )
    for language in plan.language_ids:
        create(
            "campaign_criterion",
            {
                "campaign": campaign,
                "language": {"language_constant": f"languageConstants/{language}"},
            },
        )
    if is_pmax:
        if not available_goals or not set(plan.goal_keys) <= set(available_goals):
            raise ValueError(
                "Selected conversion goals do not exist in the live account"
            )
        # Override only this new campaign; never mutate the customer-level goals.
        for key in sorted(set(available_goals)):
            category, origin = key.split(":")
            ops.append(
                {
                    "campaign_conversion_goal_operation": {
                        "update": {
                            "resource_name": f"{base}/campaignConversionGoals/-2~{category}~{origin}",
                            "biddable": key in plan.goal_keys,
                        },
                        "update_mask": {"paths": ["biddable"]},
                    }
                }
            )
        group = f"{base}/assetGroups/-3"
        create(
            "asset_group",
            {
                "resource_name": group,
                "campaign": campaign,
                "name": plan.asset_group_name,
                "status": "ENABLED",
                "final_urls": [plan.final_url],
            },
        )
        root = f"{base}/assetGroupListingGroupFilters/-3~-4"
        create(
            "asset_group_listing_group_filter",
            {
                "resource_name": root,
                "asset_group": group,
                "type_": "UNIT_INCLUDED" if plan.all_products else "SUBDIVISION",
                "listing_source": "SHOPPING",
            },
        )
        if not plan.all_products:
            for index, item in enumerate([*plan.item_ids, None], start=5):
                create(
                    "asset_group_listing_group_filter",
                    {
                        "resource_name": f"{base}/assetGroupListingGroupFilters/-3~-{index}",
                        "asset_group": group,
                        "parent_listing_group_filter": root,
                        "listing_source": "SHOPPING",
                        "type_": "UNIT_EXCLUDED" if item is None else "UNIT_INCLUDED",
                        "case_value": {
                            "product_item_id": {} if item is None else {"value": item}
                        },
                    },
                )

        def link(field, asset):
            if field in BRAND_TYPES:
                create(
                    "campaign_asset",
                    {"campaign": campaign, "asset": asset, "field_type": field},
                )
            else:
                create(
                    "asset_group_asset",
                    {"asset_group": group, "asset": asset, "field_type": field},
                )

        asset_id = -100
        for field, values in plan.text_assets().items():
            for value in values:
                asset = f"{base}/assets/{asset_id}"
                asset_id -= 1
                create("asset", {"resource_name": asset, "text_asset": {"text": value}})
                link(field, asset)
        for field, ids in sorted(plan.existing_assets.items()):
            for asset_id in ids:
                link(field, f"{base}/assets/{asset_id}")
    else:
        group = f"{base}/adGroups/-3"
        create(
            "ad_group",
            {
                "resource_name": group,
                "campaign": campaign,
                "name": plan.ad_group_name,
                "type_": "SHOPPING_PRODUCT_ADS",
                "status": "ENABLED",
                "cpc_bid_micros": plan.cpc_bid_micros,
            },
        )
        create(
            "ad_group_ad",
            {"ad_group": group, "status": "ENABLED", "ad": {"shopping_product_ad": {}}},
        )
        root = f"{base}/adGroupCriteria/-3~-4"
        data = {
            "resource_name": root,
            "ad_group": group,
            "status": "ENABLED",
            "listing_group": {"type_": "UNIT" if plan.all_products else "SUBDIVISION"},
        }
        if plan.all_products:
            data["cpc_bid_micros"] = plan.cpc_bid_micros
        create("ad_group_criterion", data)
        if not plan.all_products:
            for index, item in enumerate([*plan.item_ids, None], start=5):
                data = {
                    "resource_name": f"{base}/adGroupCriteria/-3~-{index}",
                    "ad_group": group,
                    "status": "ENABLED",
                    "negative": item is None,
                    "listing_group": {
                        "type_": "UNIT",
                        "parent_ad_group_criterion": root,
                        "case_value": {
                            "product_item_id": {} if item is None else {"value": item}
                        },
                    },
                }
                if item is not None:
                    data["cpc_bid_micros"] = plan.cpc_bid_micros
                create("ad_group_criterion", data)
    return ops
