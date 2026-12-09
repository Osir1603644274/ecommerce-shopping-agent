"""Build a bounded model view independently of the saved shopping transcript."""
import copy
import json
import re
from functools import lru_cache

from .assets import QWEN
from .language import _NUMBER
from .budget import explicit_budget_bounds
from .prompts import messages

WINDOW = 8192
INPUT_LIMIT = 6500
HISTORY_BUDGET = 640


@lru_cache(maxsize=1)
def tokenizer():
    from tokenizers import Tokenizer
    return Tokenizer.from_file(str(QWEN / "tokenizer.json"))


def tokens(text):
    return len(tokenizer().encode(text, add_special_tokens=False).ids)


def size(value):
    return tokens(json.dumps(value, ensure_ascii=False, separators=(",", ":")))


def prompt_size(stage, payload):
    # The deployed Qwen Instruct template for text-only user/assistant messages.
    conversation = "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n"
                           for m in messages(stage, payload))
    return tokens(conversation + "<|im_start|>assistant\n")


def working_memory(state):
    if "_model_memory" in state:
        return state["_model_memory"]
    memory = {"recent": [], "archived": 0, "earlier_requests": [], "preferences": []}
    for row in state.get("history", []):
        memory["recent"].append({k: row[k] for k in ("role", "content")})
        if row["role"] == "user":
            memory["preferences"] = preferences(memory["preferences"], row["content"])
    return memory


def preferences(previous, text):
    active = list(previous)
    for clause in re.split(r"[，,。；;！？!?\n]", text):
        clause = clause.strip()
        if re.search(r"取消|不再|不用|不要求|无所谓|不限|不要|不优先", clause):
            active = [term for term in active if term not in clause]
            continue
        match = re.fullmatch(r"(?:我(?:希望|想要)?|请|还是|希望|最好是)?(.{1,12}?)优先", clause)
        if not match:
            match = re.fullmatch(r"(?:我)?(?:优先考虑|优先选|优先|偏好|更喜欢)(.{1,12})", clause)
        if match:
            term = match[1].strip()
            if term and term not in active:
                active.append(term)
    return active[-12:]


def compact(memory, limit):
    # Evict complete oldest exchanges. Current constraints and preferences have
    # their own representation and survive eviction of their source messages.
    while memory["recent"] and size(memory["recent"]) > limit:
        first = memory["recent"].pop(0)
        if first["role"] == "user":
            memory["archived"] += 1
            memory["earlier_requests"] = summarize_request(memory["earlier_requests"], first["content"])
        if memory["recent"] and memory["recent"][0]["role"] == "assistant":
            memory["recent"].pop(0)


def summarize_request(earlier, text):
    # Preferences already live in their own field; copying an old preference
    # into the summary would reintroduce it even after an explicit revocation.
    clauses = [part.strip() for part in re.split(r"[，,。；;！？!?\n]", text) if part.strip()]
    excerpt = "，".join(part for part in clauses if not preferences([], part))[:80]
    return (earlier + [excerpt])[-2:] if excerpt else earlier


def commit_memory(state, text, answer):
    memory = working_memory(state)
    memory["preferences"] = preferences(memory["preferences"], text)
    memory["recent"].extend([{"role":"user", "content":text}, {"role":"assistant", "content":answer}])
    compact(memory, HISTORY_BUDGET)
    state["_model_memory"] = memory


def history_view(state):
    memory = copy.deepcopy(working_memory(state))
    compact(memory, HISTORY_BUDGET)
    view = {"history": memory["recent"]}
    if memory["preferences"]:
        view["active_preferences"] = memory["preferences"]
    if memory["archived"]:
        view["history_summary"] = {"compressed_turns": memory["archived"],
                                   "recent_archived_requests": memory["earlier_requests"]}
    return view


def prepare(stage, payload):
    prepared = copy.deepcopy(payload)
    state = prepared.get("state", {})
    user = prepared.get("user", "")
    budget_only = re.fullmatch(
        rf"\s*(?:把)?(?:预算|价格上限)?(?:先)?(?:按|改为|改成|改到|调到|降到|不超过)?\s*{_NUMBER}\s*(?:元|块钱?)"
        r"(?:以内|以下|封顶|以上|左右)?[。！!\s]*", user
    ) and explicit_budget_bounds(user)
    new_search = re.fullmatch(r"(?:请|帮我)?(?:重新搜索|重新搜|搜索|搜一下|查找|改找)(.{1,40})[。！!\s]*", user)
    refers_back = re.search(r"同款|同类|那|这|之前|上[轮次]|前面|刚才|其中|类似|相似|第|比较|对比|它|更|便宜|贵|点的|替代", user)
    from .jd_phones import SOURCE, SOURCE_WORD
    other_catalog = state.get("catalog_source") != SOURCE and SOURCE_WORD.search(user)
    if stage in ("plan", "update_plan") and not prepared.get("requested_ordinals") and (
        budget_only or (new_search or other_catalog) and not refers_back
    ):
        prepared["evidence"] = {}
        state["shown"] = []
    elif prepared.get("evidence") and re.fullmatch(
        r"(?:请问)?第[一二三四五六七八九十\d]+[款件个台](?:商品)?(?:的)?(?:现在)?"
        r"(?:多少钱|价格(?:是)?多少|品牌是什么|是什么品牌)[呢吗？?。\s]*", prepared.get("user", "")
    ):
        # Keep the title for citation and the display index for ordinal binding.
        fields = {"id", "title", "display_index", "brand"} if "品牌" in prepared["user"] else {
            "id", "title", "display_index", "demo_price_yuan", "sampled_price_yuan", "demo_price_cents",
            "sampled_price_cents", "budget_match", "price_source", "purchase_available"}
        prepared["evidence"] = {pid: {key: value for key, value in card.items() if key in fields}
                                for pid, card in prepared["evidence"].items()}
    history = state.get("history", [])
    while prompt_size(stage, prepared) > INPUT_LIMIT and history:
        first = history.pop(0)
        if history and history[0]["role"] == "assistant":
            history.pop(0)
        summary = state.setdefault("history_summary", {})
        summary["compressed_turns"] = summary.get("compressed_turns", 0) + 1
        if first["role"] == "user":
            summary["recent_archived_requests"] = summarize_request(summary.get("recent_archived_requests", []), first["content"])
    return prepared


def preferred_order(products, terms):
    aliases = {"大字": ("大字", "大字号", "大字体")}
    def priority(product):
        title = product.get("title", "")
        matches = [term for term in terms if any(word in title for word in aliases.get(term, (term,)))]
        if matches:
            product["preference_matches"] = matches
        return (product.get("match_status") != "match", -len(matches))
    return sorted(products, key=priority) if terms else products
