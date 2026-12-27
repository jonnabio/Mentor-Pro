"""RCA-012. Presentation labels must follow the answer, never the other way around."""

import copy
from collections import Counter
from itertools import permutations

import pytest

from app.generation import option_order
from app.generation.pipeline import generate_one, student_view
from app.llm.usage import MemoryUsageStore
from test_generation import FakeLlm, READING_ITEM, MATH_ITEM, bundle, catalog_conn, client_for  # noqa: F401


def meaning(item):
    return {o["text"]: (o["label"] == item["answer_key"], item["distractor_rationales"].get(o["label"]))
            for o in item["options"]}


@pytest.mark.parametrize("key", list("ABCD"))
def test_every_permutation_preserves_meaning(monkeypatch, key):
    draft = copy.deepcopy(READING_ITEM)
    draft["answer_key"] = key
    draft["distractor_rationales"] = {x: str(i) for i, x in enumerate("ABCD") if x != key}
    original = copy.deepcopy(draft)
    observed = Counter()
    for order in permutations(range(4)):
        def shuffle(options):
            options[:] = [options[i] for i in order]

        monkeypatch.setattr(option_order, "_shuffle", shuffle)
        moved = option_order.randomize_options(draft)
        assert meaning(moved) == meaning(original)
        assert [o["label"] for o in moved["options"]] == list("ABCD")
        assert [o["text"] for o in moved["options"]] == [draft["options"][i]["text"] for i in order]
        assert draft == original
        for k in ("explanation", "stem", "stimulus", "subject_checks", "cognitive_verb"):
            assert moved[k] == original[k]
        observed[moved["answer_key"]] += 1
    assert observed == dict.fromkeys("ABCD", 6)


@pytest.mark.parametrize("field,text", [
    ("stem", "Considere la tercera opción."), ("stem", "Seleccione la opción anterior."),
    ("explanation", "La respuesta correcta es **B**."), ("explanation", "A = largo × ancho"),
    ("reason", "Confunde la opción b con la correcta."), ("option", "Ambas anteriores"),
    ("stimulus", "Vea la figura D."),
    ("reason", "Confusión al pensar que 3/8 es mayor por ser el primer número mostrado"),
    ("stem", "Compare el segundo valor con el último."),
    ("stimulus", "Use la tercera fracción presentada."),
    ("option", "La primera de la lista"),
    ("explanation", "Corresponde al **último** dato indicado."),
    ("reason", "Elige la cantidad que aparece primero."),
    ("stem", "Señale el valor de la posición 2."),
    ("option", "La segunda y la cuarta"),
    ("reason", "Confunde el 1.er número con el 3.º valor."),
    ("option", "El número anterior"),
    ("stimulus", "Compare las dos últimas cifras."),
    ("stem", "Considere la alternativa número 3."),
    ("reason", "Eligió el valor situado en cuarto lugar."),
])
def test_no_rewriting_order_dependent_prose(field, text, monkeypatch):
    item = copy.deepcopy(MATH_ITEM)
    if field == "reason":
        item["distractor_rationales"]["A"] = text
    elif field == "option":
        item["options"][0]["text"] = text
    elif field == "stimulus":
        item[field] = {"type": "text", "text": text}
    else:
        item[field] = text
    monkeypatch.setattr(option_order, "_shuffle", lambda _: pytest.fail("unsafe shuffle"))
    assert option_order.randomize_options(item) == item


def test_invalid_keys_and_options_are_not_repaired(monkeypatch):
    monkeypatch.setattr(option_order, "_shuffle", lambda _: pytest.fail("invalid input"))
    for bad in ({"answer_key": "Z"}, {"options": MATH_ITEM["options"][:3]},
                {"options": MATH_ITEM["options"][::-1]}, {"distractor_rationales": {}}):
        draft = {**MATH_ITEM, **bad}
        assert option_order.randomize_options(draft) == draft


def test_new_label_is_checked_by_independent_solve_and_review(monkeypatch, catalog_conn):
    def move_to_last(options):
        options.append(options.pop(1))

    monkeypatch.setattr(option_order, "_shuffle", move_to_last)
    fake = FakeLlm([READING_ITEM], solve="D")
    out = generate_one(client_for(fake), MemoryUsageStore(), bundle(catalog_conn, "espanol", "EL01"), "medium")
    assert out.status == "accepted", out.reasons
    assert out.item["answer_key"] == out.validation["independent_solve"]["chosen_label"] == "D"
    assert meaning(out.item) == meaning(READING_ITEM)
    assert [p for p, _ in fake.calls] == ["generation", "solve", "rubric"]
    assert "answer_key" not in student_view(out.item)
    assert READING_ITEM["answer_key"] == "B"
    stale = FakeLlm([READING_ITEM], solve="B")
    rejected = generate_one(client_for(stale), MemoryUsageStore(), bundle(catalog_conn, "espanol", "EL01"), "medium")
    assert rejected.status == "rejected"


def test_math_proof_and_wrong_key_survive_permutation(monkeypatch, catalog_conn):
    monkeypatch.setattr(option_order, "_shuffle", lambda options: options.reverse())
    good = generate_one(client_for(FakeLlm([MATH_ITEM])), MemoryUsageStore(), bundle(catalog_conn), "easy")
    assert good.status == "accepted" and good.validation["math_proven"]
    assert good.item["answer_key"] == "C"
    assert meaning(good.item) == meaning(MATH_ITEM)
    bad = {**MATH_ITEM, "answer_key": "A", "distractor_rationales": dict.fromkeys("BCD", "Error numérico.")}
    wrong = generate_one(client_for(FakeLlm([bad])), MemoryUsageStore(), bundle(catalog_conn), "easy")
    assert wrong.status == "rejected" and wrong.item["answer_key"] == "D"
    assert any("M03" in reason for reason in wrong.reasons)
