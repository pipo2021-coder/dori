import pytest
from dori_portal.agent import prompt

PERSONA = "# DORI\n\nEres DORI, copanelista.\n"


def test_fixed_block_comes_first_and_is_identical_between_calls():
    a = prompt.build_instructions(PERSONA, max_words=40, tool_max_per_response=3)
    b = prompt.build_instructions(
        PERSONA,
        max_words=40,
        tool_max_per_response=3,
        context="hablaban de fútbol",
        question="¿Dori?",
    )
    assert a.startswith(PERSONA.strip())
    # Todo lo que a tiene es el prefijo exacto de b: el bloque fijo no cambia con el contexto.
    assert b.startswith(a)
    assert "40 palabras" in a
    for rule in prompt.fixed_rules(40):
        assert rule in a
    for rule in prompt.TOOL_RULES:
        assert rule in a
    assert "buscar_web" in a


def test_continuous_listening_and_the_operator_conversation_are_stated_up_front():
    # Conversación por botón (spec 2026-09-20 §5): DORI escucha todo el programa, pero
    # el nombre ya no la hace hablar — habla dentro de la conversación que abre el
    # operador. El prompt no puede seguir prometiendo lo contrario.
    a = prompt.build_instructions(PERSONA, max_words=40, tool_max_per_response=3)
    assert "escuchando el programa todo el tiempo" in a
    assert "el operador abre la conversación" in a
    assert "cuando te nombran" not in a.lower(), "el nombre ya no dispara nada"
    # Es la primera regla de aire (justo después del encabezado de la sección).
    assert a.index("Reglas de aire") < a.index("escuchando el programa todo el tiempo")
    assert a.index("escuchando el programa todo el tiempo") < a.index("hasta 3 herramientas")


def test_tool_max_per_response_is_a_parameter_stated_in_the_text():
    three = prompt.build_instructions(PERSONA, max_words=40, tool_max_per_response=3)
    assert "hasta 3 herramientas por respuesta" in three


def test_tool_max_per_response_of_one_uses_the_singular_not_hasta_1():
    # Minor (ronda 1): "hasta 1 herramientas" lee mal — con el tope en 1, singular.
    one = prompt.build_instructions(PERSONA, max_words=40, tool_max_per_response=1)
    assert "una herramienta por respuesta" in one
    assert "hasta 1" not in one


def test_context_and_question_go_at_the_end_and_only_when_given():
    text = prompt.build_instructions(
        PERSONA,
        max_words=40,
        tool_max_per_response=3,
        context="hablaban de fútbol",
        question="Dori, ¿qué opinas?",
    )
    assert text.index("hablaban de fútbol") < text.index("Dori, ¿qué opinas?")
    assert "Contexto" in text and "Te acaban de decir" in text
    plain = prompt.build_instructions(PERSONA, max_words=40, tool_max_per_response=3)
    assert "Contexto" not in plain and "Te acaban de decir" not in plain


def test_max_words_is_a_parameter_not_a_constant():
    text = prompt.build_instructions(PERSONA, max_words=25, tool_max_per_response=3)
    assert "25 palabras" in text


def test_the_wake_rule_uses_the_configured_max_words_not_a_hardcoded_forty():
    # Minor 7 (revisión final): la regla del disparo decía "40 palabras o menos" fijo
    # mientras la línea de al lado interpolaba max_words — con otro tope, la sesión se
    # llevaba dos cifras distintas y ganaba la que el modelo quisiera.
    text = prompt.build_instructions(PERSONA, max_words=25, tool_max_per_response=3)
    assert "en 25 palabras o menos" in text
    assert "40" not in text
    assert "en 25 palabras o menos" in "\n".join(prompt.fixed_rules(25))


def test_the_rules_are_written_in_neutral_spanish_without_voseo():
    # Minor 8 (revisión final): "Podés"/"usás"/"llegás" desafinaban el carácter, que
    # habla en español neutro en todo el resto del prompt y de la pantalla.
    for tope in (1, 3):
        text = prompt.build_instructions(PERSONA, max_words=40, tool_max_per_response=tope)
        for voseo in ("Podés", "usás", "llegás"):
            assert voseo not in text
    assert "Puedes usar una herramienta" in prompt.build_instructions(
        PERSONA, max_words=40, tool_max_per_response=1
    )
    assert "Puedes usar hasta 3 herramientas" in prompt.build_instructions(
        PERSONA, max_words=40, tool_max_per_response=3
    )


def test_load_persona_reads_the_file_and_names_it_when_missing(tmp_path):
    path = tmp_path / "dori.md"
    path.write_text("# DORI\n", encoding="utf-8")
    assert prompt.load_persona(str(path)) == "# DORI\n"
    with pytest.raises(FileNotFoundError, match="no-existe.md"):
        prompt.load_persona(str(tmp_path / "no-existe.md"))


def test_daily_data_goes_after_the_fixed_block_and_before_the_context():
    base = prompt.build_instructions(PERSONA, max_words=40, tool_max_per_response=3)
    text = prompt.build_instructions(
        PERSONA,
        max_words=40,
        tool_max_per_response=3,
        data="- Tipo de cambio oficial del dólar: 12,06",
        context="hablaban de fútbol",
    )
    assert text.startswith(base), "los datos del día no rompen el caché del bloque fijo"
    assert text.index("12,06") < text.index("hablaban de fútbol")
    assert "Datos del día" not in base


def test_long_answers_are_allowed_only_when_asked_to_read_or_detail():
    text = prompt.build_instructions(
        PERSONA, max_words=40, max_words_long=120, tool_max_per_response=3
    )
    assert "Máximo 40 palabras por intervención" in text
    assert "si te piden leer, detallar o enumerar algo" in text
    assert "puedes llegar a 120 palabras" in text
    # Sin tope largo configurado, no hay excepción que ofrecer.
    assert "120" not in prompt.build_instructions(PERSONA, max_words=40, tool_max_per_response=3)


def test_search_only_for_current_facts_and_never_read_a_tool_failure():
    # Pedido del usuario (2026-09-24): DORI buscaba preguntas abiertas que podía contestar
    # sola, y cuando la búsqueda fallaba leía el error al aire.
    text = prompt.build_instructions(PERSONA, max_words=40, tool_max_per_response=3)
    assert "Preguntas abiertas, opiniones y explicaciones las contestas directo" in text
    assert "buscar_web solo para datos actuales" in text
    assert "Si una herramienta falla o tarda, no lo anuncias ni lees el error" in text
    assert "Úsalas solo si la pregunta lo necesita" not in text
