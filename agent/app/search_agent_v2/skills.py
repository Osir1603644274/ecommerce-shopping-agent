"""Register local Skill metadata once. Read instructions only on a tool call."""
from dataclasses import dataclass
from pathlib import Path
import re


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    path: Path


def _metadata(stream, path):
    # Deliberately limited to name and description on single, plain-text lines.
    if stream.readline(1024).strip() != "---":
        raise ValueError(f"Missing Skill metadata: {path}")
    fields = {}
    for _ in range(2):
        key, _, value = stream.readline(1024).partition(":")
        if key not in ("name", "description") or key in fields or not value.strip():
            raise ValueError(f"Invalid Skill metadata: {path}")
        fields[key] = value.strip()
    if (stream.readline(1024).strip() != "---" or fields["name"] != path.parent.name
            or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", fields["name"])):
        raise ValueError(f"Invalid Skill name or header: {path}")
    return Skill(path=path, **fields)


def discover_skills(directory):
    root = Path(directory).resolve()
    catalog = {}
    for path in sorted(root.glob("*/SKILL.md")):
        if path.resolve() != path:
            raise ValueError("Skill must be a local file in its own directory")
        with path.open(encoding="utf-8-sig") as stream:
            skill = _metadata(stream, path)
        catalog[skill.name] = skill
    return catalog


REGISTRY = discover_skills(Path(__file__).resolve().parents[2] / "skills")


def simple_availability(user):
    """A plain stock/catalog question has no comparative buying task."""
    return bool(re.search(r"(?:有|卖|能买到).{1,24}(?:吗|么|没)[？?。 ]*$", user)
                and not re.search(r"适合|游戏|摄影|拍照|续航|散热|推荐|比较|性能|值得|长辈|老人|学生", user))


def needs_test_evidence(user):
    """A product title cannot substantiate a game or thermal measurement."""
    return bool(re.search(r"散热|温度|发热|烫手|帧率|续航实测|适合.{0,6}(?:游戏|电竞|原神|王者|和平精英)", user))


def load_skill(name: str) -> str:
    """Return the registered body for the current turn, never a caller-supplied path."""
    skill = REGISTRY.get(name)
    if skill is None or skill.path.resolve() != skill.path:
        raise ValueError("未注册的选购技能")
    with skill.path.open(encoding="utf-8-sig") as stream:
        if _metadata(stream, skill.path) != skill:
            raise ValueError("技能目录已变更，请重新注册")
        body = stream.read(4097)
    if not body.strip() or len(body) > 4096:
        raise ValueError("选购技能正文为空或超过长度限制")
    return body.strip()


def phone_evidence(payload):
    """Only mapped, unambiguous JD products with facts are eligible for citations."""
    unresolved = set(payload.get("unresolved_ids") or ())
    eligible = {}
    for product in payload.get("products", []):
        pid = product["id"]
        if not pid.startswith("jd:") or pid in unresolved or not product.get("model_key"):
            continue
        ids = [fact["evidence_id"] for fact in product.get("facts", [])
               if fact.get("evidence_id") and fact.get("value") not in (None, "")]
        if ids:
            eligible[pid] = list(dict.fromkeys(ids))
    return eligible


def validate_phone_compare(value, payload):
    """Validate even on model backends without constrained JSON decoding."""
    from .schemas import output_schema
    from jsonschema import Draft202012Validator
    error = next(Draft202012Validator(output_schema("phone_compare", payload)).iter_errors(value), None)
    if error:
        raise ValueError("仅能选择候选商品及其本机型的非空 evidence_ids。证据不足时返回空 picks 和 insufficient。")
    ids = [row["id"] for row in value["picks"]]
    if len(set(ids)) != len(ids):
        raise ValueError("不要重复选择同一商品")
    return value
