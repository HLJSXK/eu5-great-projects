"""Evaluate the sale's scope/arithmetic contract; engine UI/stockpile limits are external."""

from pathlib import Path
import re

import pytest

from test_wonder_priority_proposals import child, parse


ROOT = Path(__file__).resolve().parents[1]
SOURCE = (ROOT / "src/in_game/common/scripted_effects/tv_market_trade_effects.txt").read_text(encoding="utf-8-sig")


class Sale:
    def __init__(self, price=9.86655):
        # Deliberately no capital: payment must use the supplied market.
        self.country = {"gold": 100}
        self.market = {"price": price, "stockpile": 0}
        self.scopes = {"target_market": self.market}
        self.calls = []
        self.tooltips = []

    def value(self, token, current):
        if isinstance(token, tuple):
            result = 0
            for node in token:
                if node.key == "value":
                    result = self.value(node.value, current)
                elif node.key == "multiply":
                    result *= self.value(node.value, current)
                else:
                    raise AssertionError(node)
            return result
        if token.startswith('"'):
            match = re.fullmatch(r'"goods:tv_wonder_materials\.price_in_market\((scope:\w+)\)"', token)
            assert match, token
            return self.value(match[1], current)["price"]
        if token == "goods:tv_wonder_materials":
            return token
        if token.startswith("scope:"):
            return self.scopes.get(token.removeprefix("scope:"))
        if token in current:
            return current[token]
        return float(token)

    def condition(self, nodes, current):
        for node in nodes:
            if node.key == "exists":
                passed = self.value(node.value, current) is not None
            else:
                assert node.op == ">", node
                passed = self.value(node.key, current) > self.value(node.value, current)
            if not passed:
                return False
        return True

    def run(self, nodes, current):
        for node in nodes:
            if node.key == "if":
                if self.condition(child(node.children, "limit").children, current):
                    self.run(tuple(n for n in node.children if n.key != "limit"), current)
            elif node.key == "save_scope_value_as":
                self.scopes[child(node.children, "name").value] = self.value(child(node.children, "value").value, current)
            elif node.key == "save_scope_as":
                self.scopes[node.value] = current
            elif node.key == "custom_description":
                self.tooltips.append(self.value(child(node.children, "value").value, current))
                self.run(child(node.children, "hidden_effect").children, current)
            elif node.key.startswith("scope:"):
                self.run(node.children, self.value(node.key, current))
            elif node.key == "add_gold":
                assert current is self.country
                payout = self.value(node.value, current)
                current["gold"] += payout
                self.calls.append((node.key, payout))
            elif node.key == "add_goods_supply":
                assert current is self.market
                assert self.value(child(node.children, "goods").value, current) == "goods:tv_wonder_materials"
                amount = self.value(child(node.children, "amount").value, current)
                current["stockpile"] += amount
                # Detect payment after inventory changes: use the pre-sale quote.
                current["price"] = 0.5
                self.calls.append((node.key, amount))
            else:
                # Reject monthly effects and native sales.
                raise AssertionError(f"Unexpected sale effect: {node}")

    def call(self, amount=400):
        script = SOURCE.replace("$market$", "scope:target_market")
        self.run(child(parse(script), f"tv_sell_wonder_materials_{amount}_effect").children, self.country)


@pytest.mark.parametrize("amount", [200, 400, 600])
@pytest.mark.parametrize("price", [0, 0.5, 9.86655, 30])
def test_full_target_market_value_paid_once_before_inventory_changes(amount, price):
    sale = Sale(price=price)
    sale.call(amount)
    assert sale.country["gold"] == pytest.approx(100 + amount * price)
    assert sale.market["stockpile"] == amount
    assert sale.calls == [("add_gold", pytest.approx(amount * price)), ("add_goods_supply", amount)]
    assert sale.tooltips == [pytest.approx(amount * price)]


def test_price_read_each_call_and_same_quote_used_for_display_and_payment():
    sale = Sale(price=5)
    sale.call(200)
    assert sale.country["gold"] == 1100
    assert sale.market["stockpile"] == 200
    sale.market["price"] = 2
    sale.call(600)
    assert sale.country["gold"] == 2300
    assert sale.market["stockpile"] == 800
    assert sale.tooltips == [1000, 1200]


@pytest.mark.parametrize("amount", [200, 400, 600])
def test_missing_market_does_not_pay_add_inventory_or_render_price(amount):
    sale = Sale()
    del sale.scopes["target_market"]
    sale.call(amount)
    assert sale.calls == []
    assert sale.tooltips == []


@pytest.mark.parametrize("amount", [200, 400, 600])
def test_description_has_one_scalar_value_and_quantity_is_fixed_in_real_effect(amount):
    script = re.sub(r"(?m)#.*$", "", SOURCE)
    assert "SCOPE." not in script
    assert "custom_tooltip" not in script
    assert set(re.findall(r"\$([^$]+)\$", script)) == {"market"}
    body = child(parse(SOURCE), f"tv_sell_wonder_materials_{amount}_effect").children
    execution = child(body, "if").children
    description = child(execution, "custom_description").children
    values = [node for node in description if node.key == "value"]
    # The old test interpreter accepted a calculation block here; that did not
    # establish the game's custom_description parser accepts that representation.
    assert len(values) == 1
    assert values[0].value == "scope:tv_market_trade_gold"
    assert not values[0].children
    capture = child(execution, "$market$")
    assert child(capture.children, "save_scope_as").value == "tv_market_trade_market"
    quote = child(child(execution, "save_scope_value_as").children, "value").children
    formula = child(quote, "value").value
    # Actual engine error.log reported price_in_marketscope:...market$).
    # Python str.replace does not model Jomini's expansion inside quoted calls;
    # ensure the shipped expression contains no macro to expand in that position.
    assert formula == '"goods:tv_wonder_materials.price_in_market(scope:tv_market_trade_market)"'
    assert "$" not in formula
    assert child(description, "text").value == f"tv_sell_wonder_materials_{amount}_text"
    assert child(description, "object").value == "$market$"
    hidden = child(description, "hidden_effect").children
    assert [n.key for n in hidden] == ["add_gold", "$market$"]
    assert child(child(hidden, "add_gold").children, "value").value == values[0].value
    market = child(hidden, "$market$").children
    assert [n.key for n in market] == ["add_goods_supply"]
    supply = child(market, "add_goods_supply").children
    assert child(supply, "amount").value == str(amount)
    assert child(supply, "goods").value == "goods:tv_wonder_materials"


def test_wonder_descriptions_have_only_value_and_explicit_market_context():
    from scripts_engineering_department.gen_market_trade_localization import (
        EFFECTS, LOCALIZATION_LANGUAGES, PLUNDER_GOODS_AMOUNT, REGISTRATION, effects, registration, render,
    )
    from scripts.localization_grades import read_entries

    assert REGISTRATION.read_text(encoding="utf-8-sig") == registration()
    assert EFFECTS.read_text(encoding="utf-8-sig") == effects()
    for language in LOCALIZATION_LANGUAGES:
        path = ROOT / f"src/main_menu/localization/{language}/tv_market_trade_l_{language}.yml"
        assert path.read_bytes().startswith(b"\xef\xbb\xbf")
        assert path.read_text(encoding="utf-8-sig") == render(language)
        for key, text in read_entries(path).items():
            assert set(re.findall(r"\$([^$|]+)(?:\|[^$]*)?\$", text)) == {"VALUE"}, key
            assert "SCOPE" not in text and "COUNTRY" not in text
            assert "ShowGoodsName('tv_wonder_materials')" in text
            assert any(f"+{amount:.2f}" in text for amount in PLUNDER_GOODS_AMOUNT.values())
            assert "\\n" not in text
