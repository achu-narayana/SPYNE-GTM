"""An offline stand-in model so the whole flow runs without keys or network.

It goes through the real router (quota, cache, validation), but answers from rules:
the writer returns the template draft, the critic passes drafts that pass the fact check,
and the classifier uses keywords. It is labelled ``fake`` everywhere it appears.
"""

import json
import re

from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.runnables import RunnableConfig

from spyne_gtm.llm.router import ChatClient
from spyne_gtm.llm.settings import Candidate, Endpoint, LLMRoutes

FAKE_TASKS = ("write", "critique", "classify_reply", "draft_reply")


def fake_routes(base: LLMRoutes) -> LLMRoutes:
    return LLMRoutes.model_validate(
        {
            **base.model_dump(exclude={"providers", "routes"}),
            "providers": {"fake": {"base_url": "fake://offline", "limits": {}}},
            "routes": {
                task: [{"provider": "fake", "model": f"fake-{task}"}] for task in FAKE_TASKS
            },
        }
    )


def _block(text: str, tag: str) -> str:
    match = re.search(rf"<{tag}>\n(.*)\n</{tag}>", text, re.DOTALL)
    return match.group(1) if match else ""


def _answer(task: str, prompt: str) -> str:
    # Imported here: the writer imports the router, which must not depend on this module.
    from spyne_gtm.agents.writer import WriterInput, template_draft
    from spyne_gtm.sales.evidence import Evidence

    if task == "write":
        data = json.loads(_block(prompt, "DATA"))
        evidence = [
            Evidence(
                id=e["id"],
                kind=_kind(e["fact"]),
                fact=e["fact"],
                value=e["value"],
                source_url="https://fake.invalid/",
            )
            for e in data["EVIDENCE"]
        ]
        name = data["company_name"] if data["company_name"] != "(not shown)" else ""
        item = WriterInput(
            "fake.test",
            name,
            data["icp_tier"],
            evidence,
            data["CLAIMS"],
            data["sender_first_name"],
            audience=data.get("AUDIENCE"),
        )
        return template_draft(item).model_dump_json()
    if task == "critique":
        return json.dumps({"verdict": "pass", "problems": []})
    if task == "classify_reply":
        text = _block(prompt, "REPLY").casefold()
        for words, label in (
            (("no thanks", "not interested", "we already"), "not_interested"),
            (("later", "next quarter", "not right now"), "not_now"),
            (("price", "pricing", "demo", "call", "interested", "sounds good"), "interested"),
            (("how much", "how does", "?"), "question"),
        ):
            if any(w in text for w in words):
                return json.dumps({"label": label, "confidence": 0.8})
        return json.dumps({"label": "other", "confidence": 0.4})
    return "{}"


def _kind(fact: str) -> str:
    fact = fact.casefold()
    for needle, kind in (
        ("photos on average", "photos_per_vehicle"),
        ("360-degree", "has_360"),
        ("video", "has_video"),
        ("photo width", "image_width"),
        ("vehicles", "inventory_count"),
        ("imagery", "photo_vendor"),
    ):
        if needle in fact:
            return kind
    return "platform"


def fake_client(candidate: Candidate, endpoint: Endpoint, routes: LLMRoutes) -> ChatClient:
    task = candidate.model.removeprefix("fake-")

    class Client:
        async def ainvoke(
            self, input: list[BaseMessage], config: RunnableConfig | None = None
        ) -> BaseMessage:
            prompt = str(input[1].content)  # [system, user, (repair request)]
            return AIMessage(_answer(task, prompt))

    return Client()
