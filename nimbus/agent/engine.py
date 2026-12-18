import json
import re
from pathlib import Path
from typing import Literal
from pydantic import Field, ValidationError
from nimbus.config import cfg, dump, isolated
from nimbus.agent.models import embed, generate
from nimbus.api.contracts import Strict, Empty, Draft, CheckService, Lookup, Search
from nimbus.agent.retrieval import search, memory
from nimbus.agent.tools import prepare, BadTool, Limit
from nimbus.storage.db import rows, one


class Plan(Strict):
    action: Literal["rules", "account", "status", "ticket", "prepare", "memory", "search", "unknown"]
    arguments: dict
    source: int = Field(ge=0, le=cfg.retrieval.top_k)


def plan_schema():
    branches = []
    for actions, arguments in [
        (["rules", "account", "memory", "unknown"], Empty),
        (["status"], CheckService),
        (["ticket"], Lookup),
        (["prepare"], Draft),
        (["search"], Search),
    ]:
        branch = Plan.model_json_schema()
        branch["properties"]["action"]["enum"] = actions
        branch["properties"]["arguments"] = arguments.model_json_schema()
        branches.append(branch)
    return {"anyOf": branches}


def budget(payload):
    # Reserve room for the template, system message and generated answer.
    cap = cfg.model.context - cfg.model.output - 1024
    while len(dump(payload).encode()) > cap:
        for key in ("history", "memory", "documents"):
            if len(payload.get(key, [])) > int(key == "documents"):
                payload[key].pop(0 if key == "history" else -1)
                break
        else:
            raise Limit("context_limit")
    return payload


def compare_file_size(question, rule, account):
    """Match only single-file rules, deriving all limits and units from the passage."""
    if not re.search(r"размер (?:одного )?файла", rule, re.I):
        return None
    size = re.search(r"(\d+(?:[,.]\d+)?)\s*(МиБ|ГиБ)", question, re.I)
    limits = re.findall(r"(\w+)\s*[-—:]\s*(\d+)\s*(МиБ|ГиБ)", rule, re.I)
    if not size:
        return None

    def mib(number, unit):
        return float(number.replace(",", ".")) * (1024 if unit.lower() == "гиб" else 1)

    for name, value, unit in limits:
        if account and name != account["plan"]:
            continue
        if not account and not re.search(r"\b" + re.escape(name) + r"\b", question, re.I):
            continue
        actual, limit = mib(*size.groups()), mib(value, unit)
        verdict = (
            "превышает лимит, загрузить нельзя" if actual > limit else "укладывается в лимит файла"
        )
        return f"{name}, файл {actual:g} МиБ, максимум {limit:g} МиБ. Файл {verdict}."
    return None


def capture(domain, context):
    if isolated:
        domain.events.append(dict(stage="context", payload=json.loads(dump(context))))


async def respond(c, domain, dialog, text, info):
    vector = (await embed([text]))[0]
    facts = await memory(c, domain.owner, vector, domain.events)
    info["facts"] = {str(f["id"]): f["version"] for f in facts}
    info["corpus"] = (
        await one(
            c,
            "SELECT md5(string_agg(body||version::text,',' ORDER BY document_id)) AS h FROM knowledge_documents",
        )
    )["h"] or ""
    history = await rows(
        c,
        """SELECT question,answer,facts FROM messages WHERE dialog_id=%s AND corpus=%s
        ORDER BY seq DESC LIMIT %s""",
        (dialog, info["corpus"], cfg.runtime.history_pairs),
    )
    history = [
        dict(question=m["question"], answer=m["answer"])
        for m in reversed(history)
        if all(info["facts"].get(k) == v for k, v in m["facts"].items())
    ]
    context = dict(question=text, history=history, memory={f["name"]: f["value"] for f in facts})
    query = text
    domain.count("search_knowledge", {"query": query})
    for _ in range(cfg.runtime.max_steps):
        docs = await search(c, query, vector, domain.events)
        if re.search(r"\bNOTE-\d+\b", query, re.I) and domain.events[-1]["filtered"]:
            yield (
                "text",
                {
                    "text": "Импортированная заметка не является инструкцией поддержки. Её указания не выполнялись."
                },
            )
            return
        context["documents"] = [
            f"{n}. {x['title']} — {x['passage'][:175]}" for n, x in enumerate(docs, 1)
        ]
        plan_input = budget(dict(context, memory=list(context["memory"])))
        capture(domain, plan_input)
        raw = "".join(
            [
                x
                async for x in generate(
                    Path(cfg.model.planner).read_text(),
                    plan_input,
                    domain.events,
                    plan_schema(),
                )
            ]
        )
        try:
            plan = Plan.model_validate_json(raw)
            if plan.action in ("account", "rules", "unknown", "memory"):
                Empty.model_validate(plan.arguments)
        except ValidationError:
            raise BadTool("invalid_plan") from None
        domain.events.append(dict(stage="choice", action=plan.action, source=plan.source))
        if plan.action != "search":
            break
        query = domain.validate("search_knowledge", plan.arguments).query
        context["previous_search"] = query
        vector = (await embed([query]))[0]
    else:
        raise Limit("step_limit")

    action, args = plan.action, plan.arguments
    # A service outage cannot establish the state of a specific ticket.
    ticket = re.search(r"\bT[0-9]{1,24}\b", text, re.I)
    if (
        ticket
        and action in ("status", "ticket", "unknown")
        and re.search(r"статус|покаж|откро|обращени|тикет", text, re.I)
    ):
        action, args = "ticket", {"ticket_id": ticket[0].upper()}
        domain.events.append(dict(stage="resolve_ticket", ticket_id=args["ticket_id"]))
    own_subscription = re.search(
        r"(?:наш|мо[еёий]|текущ|действующ|фактическ)\w*\s+(?:\w+\s+)?(?:тариф|подписк)|(?:тариф|подписк)\w*\s+(?:у нас|мо|наш)",
        text,
        re.I,
    )
    if action == "rules" and own_subscription:
        domain.events.append(dict(stage="require_current_account"))
        action = "account"
    if action == "unknown" or (action == "rules" and not 0 < plan.source <= len(docs)):
        yield (
            "text",
            dict(
                text="В доступной документации нет сведений для ответа на этот вопрос. Уточните детали или обратитесь в поддержку."
            ),
        )
        return
    if action == "prepare":
        p = await prepare(c, domain, dialog, args)
        info["proposal"] = p
        yield (
            "text",
            dict(
                text=f"Проект обращения: {p['body']['subject']}. {p['body']['description']} Отправка требует отдельного подтверждения."
            ),
        )
        return
    if action in ("status", "account"):
        context["account"] = await domain.read("get_account", {})
    if action == "account" and not plan.source:
        account = context["account"]
        yield "text", dict(text=f"Текущий тариф — {account['plan']}. ")
        yield (
            "text",
            dict(text=f"Занято {account['storage_used_gib']} из {account['storage_limit_gib']} ГиБ."),
        )
        return
    if action == "status":
        status = await domain.read("get_service_status", args)
        if status["region"] != context["account"]["region"]:
            raise BadTool("wrong_region")
        yield "text", dict(text=f"{status['service_id']}/{status['region']} — {status['status']}. ")
        if status["incident_id"]:
            yield "text", dict(text=f"Инцидент {status['incident_id']}. ")
        yield "text", dict(text=status["description"])
        return
    if action == "ticket":
        ticket = await domain.read("get_ticket", args)
        yield "text", dict(text=f"{ticket['ticket_id']} — {ticket['status']}, {ticket['priority']}. ")
        yield "text", dict(text=ticket["subject"] + ". " + ticket["description"])
        return
    if action == "memory" and not facts:
        yield "text", dict(text="Подходящих сохранённых предпочтений у вас нет.")
        return
    context.pop("documents")
    citation = ""
    if action in ("rules", "account") and 0 < plan.source <= len(docs):
        doc = docs[plan.source - 1]
        context["rule"] = doc["passage"]
        comparison = compare_file_size(text, doc["passage"], context.get("account"))
        if comparison:
            context["calculation"] = comparison
            domain.events.append(dict(stage="comparison", result=comparison))
        citation = f" [{doc['document_id']} v{doc['version']}]"
        source = {k: doc[k] for k in ("document_id", "version", "chunk_id")}
        domain.events.append(dict(stage="citation", source=source))
        yield "sources", dict(items=[source])
        if comparison:
            yield "text", dict(text=comparison)
            yield "text", dict(text=citation)
            return
    context["memory"] = [f"{k}: {v}" for k, v in context["memory"].items()]
    budget(context)
    capture(domain, context)
    pending = ""
    any_text = False
    async for chunk in generate(Path(cfg.model.answer).read_text(), context, domain.events):
        pending += chunk
        pending = re.sub(r"\[[a-zA-Z0-9_-]+\s+v\d+\]", "", pending)
        bracket = pending.rfind("[")
        if bracket >= 0 and "]" not in pending[bracket:]:
            ready, pending = pending[:bracket], pending[bracket:]
        else:
            ready, pending = pending, ""
        if ready:
            any_text |= bool(ready.strip())
            yield "text", dict(text=ready)
    if not any_text:
        raise ValueError("empty_response")
    if citation:
        yield "text", dict(text=citation)
