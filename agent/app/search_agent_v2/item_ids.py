"""KuaiSearch item IDs in the search agent and its archived conversations."""
import re


def item_id(value: str) -> str:
    native = value.removeprefix("kuaisearch:")
    if not re.fullmatch(r"[1-9][0-9]{0,11}", native):
        raise ValueError("Invalid KuaiSearch item ID")
    return native


def upgrade_ids(value, field=None):
    """Normalize archived ID fields without rewriting chat or product text."""
    if isinstance(value, list):
        return [upgrade_ids(row, field) for row in value]
    if isinstance(value, dict):
        return {(item_id(key) if field == "evidence" and key.startswith("kuaisearch:") else key):
                upgrade_ids(row, key) for key, row in value.items()}
    if (field in {"id", "ids", "shown", "references", "product_ids", "duplicate_ids",
                  "rrf_and_addback", "docid", "sourceDocid", "productIds", "bm25", "dpr"}
            and isinstance(value, str) and re.fullmatch(r"kuaisearch:[1-9][0-9]{0,11}", value)):
        return item_id(value)
    return value
