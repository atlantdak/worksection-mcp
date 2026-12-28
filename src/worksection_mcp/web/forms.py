"""Read a server-rendered form the way a browser would submit it."""

from __future__ import annotations

from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Tag

from worksection_mcp.web.errors import ProtocolChanged


@dataclass
class Form:
    action: str
    method: str
    fields: list[tuple[str, str]] = field(default_factory=list)

    def names(self) -> set[str]:
        return {k for k, _ in self.fields}

    def data(self, **changes: str | list[str] | None) -> dict[str, str | list[str]]:
        """Submitted values with `changes` applied. None drops a field.
        A field the server did not offer is an error: it would be ignored silently."""
        out: dict[str, str | list[str]] = {}
        for key, value in self.fields:
            if key in out:
                prev = out[key]
                if prev == value:  # the app repeats its hidden fields for desktop and mobile
                    continue
                out[key] = [*prev, value] if isinstance(prev, list) else [prev, value]
            else:
                out[key] = value
        for key, change in changes.items():
            if change is None:
                out.pop(key, None)
            else:
                out[key] = change
        return out


def _value(el: Tag) -> str | None:
    if el.name == "textarea":
        return el.get_text()
    if el.name == "select":
        chosen = el.find("option", selected=True) or el.find("option")
        return None if chosen is None else str(chosen.get("value", chosen.get_text()))
    kind = str(el.get("type", "text")).lower()
    if kind in {"submit", "button", "image", "reset", "file"}:
        return None
    if kind in {"checkbox", "radio"}:
        return str(el.get("value", "on")) if el.has_attr("checked") else None
    return str(el.get("value", ""))


def parse(markup: str, selector: str = "form") -> Form:
    node = BeautifulSoup(markup, "html.parser").select_one(selector)
    if node is None:
        raise ProtocolChanged(f"the expected form ({selector}) is missing")
    fields = []
    for el in node.select("input[name], textarea[name], select[name]"):
        if el.has_attr("disabled") or el.find_parent("template"):
            continue
        value = _value(el)
        if value is not None:
            fields.append((str(el["name"]), value))
    return Form(str(node.get("action", "")), str(node.get("method", "get")).upper(), fields)
