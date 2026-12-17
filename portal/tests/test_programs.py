import pytest
from dori_portal.agent import programs
from dori_portal.agent.tools import registry


def test_start_creates_a_program_and_stop_closes_it(conn):
    program_id = programs.start(conn, now=1000, operator_email="a@b.c", theme="noche")
    row = programs.get(conn, program_id)
    assert row["started_at"] == 1000 and row["ended_at"] is None
    assert row["operator_email"] == "a@b.c" and row["theme"] == "noche"
    assert programs.active(conn)["id"] == program_id

    programs.stop(conn, program_id, now=1500, audio_seconds=300, cost_usd="0.25")
    row = programs.get(conn, program_id)
    assert (row["ended_at"], row["audio_seconds"], row["cost_usd"]) == (1500, 300, "0.25")
    assert programs.active(conn) is None


def test_only_one_program_can_be_active_at_a_time(conn):
    programs.start(conn, now=1000, operator_email="a@b.c", theme="noche")
    with pytest.raises(programs.RuleError, match="ya hay un programa en curso"):
        programs.start(conn, now=1001, operator_email="a@b.c", theme="papel")


def test_starting_again_after_stopping_is_allowed(conn):
    first = programs.start(conn, now=1000, operator_email="a@b.c", theme="noche")
    programs.stop(conn, first, now=1500, audio_seconds=1, cost_usd="0")
    second = programs.start(conn, now=1600, operator_email="a@b.c", theme="papel")
    assert second != first
    assert programs.active(conn)["id"] == second


def test_stop_is_not_idempotent_a_second_stop_raises(conn):
    program_id = programs.start(conn, now=1000, operator_email="a@b.c", theme="noche")
    programs.stop(conn, program_id, now=1500, audio_seconds=1, cost_usd="0")
    with pytest.raises(ValueError, match="ya está detenido"):
        programs.stop(conn, program_id, now=1600, audio_seconds=2, cost_usd="0.1")


def test_stop_on_an_unknown_program_raises(conn):
    with pytest.raises(ValueError):
        programs.stop(conn, 999, now=1500, audio_seconds=1, cost_usd="0")


def test_transcripts_are_only_accepted_while_the_program_is_active(conn):
    program_id = programs.start(conn, now=1000, operator_email="a@b.c", theme="noche")
    transcript_id = programs.add_transcript(
        conn, program_id, t_s=10, text="hablaban de fútbol", triggered=False
    )
    assert transcript_id is not None
    rows = programs.recent_transcripts(conn, program_id, limit=10)
    assert rows[0]["text"] == "hablaban de fútbol" and rows[0]["triggered"] == 0

    programs.stop(conn, program_id, now=1500, audio_seconds=1, cost_usd="0")
    with pytest.raises(ValueError, match="no está activo"):
        programs.add_transcript(conn, program_id, t_s=20, text="ya no se graba", triggered=False)


def test_transcripts_reject_the_wrong_program_id_even_if_another_one_is_active(conn):
    programs.start(conn, now=1000, operator_email="a@b.c", theme="noche")
    with pytest.raises(ValueError, match="no está activo"):
        programs.add_transcript(conn, 999, t_s=10, text="x", triggered=False)


def test_transcripts_reject_text_over_the_length_cap(conn):
    program_id = programs.start(conn, now=1000, operator_email="a@b.c", theme="noche")
    with pytest.raises(ValueError):
        programs.add_transcript(conn, program_id, t_s=10, text="x" * 2001, triggered=False)


def test_recent_transcripts_orders_newest_first_and_respects_the_limit(conn):
    program_id = programs.start(conn, now=1000, operator_email="a@b.c", theme="noche")
    for t_s in (10, 20, 30):
        programs.add_transcript(conn, program_id, t_s=t_s, text=f"minuto {t_s}", triggered=False)
    rows = programs.recent_transcripts(conn, program_id, limit=2)
    assert [row["t_s"] for row in rows] == [30, 20]


def test_set_state_and_state_round_trip_words_as_a_list(conn):
    programs.set_state(
        conn, state="speaking", words=["hola", "que", "tal"], theme="papel", now=2000
    )
    result = programs.state(conn)
    assert result["state"] == "speaking"
    assert result["words"] == ["hola", "que", "tal"]
    assert result["theme"] == "papel"
    assert result["imagen"] is None
    assert result["updated_at"] == 2000


def test_state_defaults_before_anything_was_ever_set(conn):
    result = programs.state(conn)
    assert result["state"] == "idle" and result["words"] == [] and result["imagen"] is None


def test_set_state_rejects_an_unknown_state(conn):
    with pytest.raises(ValueError, match="estado desconocido"):
        programs.set_state(conn, state="volando", words=[], theme="noche", now=2000)


def test_set_state_never_touches_the_image(conn):
    # Hallazgo importante 2 (ronda 1): set_state ya no acepta ningún parámetro de
    # imagen — antes, un estado con imagen_id=None apagaba a ciegas la que ya se
    # estaba mostrando sola (auto-show de la herramienta).
    registry.set_overlay_image(conn, 42, now=1000)
    programs.set_state(conn, state="ready", words=[], theme="noche", now=2000)
    assert registry.overlay_image(conn) == 42
    result = programs.state(conn)
    assert result["imagen"] == 42
    assert result["state"] == "ready"


def test_increment_reconnects_stops_at_the_cap_and_a_rejected_attempt_does_not_count(conn):
    program_id = programs.start(conn, now=1000, operator_email="a@b.c", theme="noche")
    assert programs.increment_reconnects(conn, program_id, max_reconnects=2) is True
    assert programs.get(conn, program_id)["reconnects"] == 1
    assert programs.increment_reconnects(conn, program_id, max_reconnects=2) is True
    assert programs.get(conn, program_id)["reconnects"] == 2
    # En el tope: no suma un tercero, ni deja la fila en 3.
    assert programs.increment_reconnects(conn, program_id, max_reconnects=2) is False
    assert programs.get(conn, program_id)["reconnects"] == 2


def test_increment_reconnects_on_an_unknown_program_is_false_not_an_error(conn):
    assert programs.increment_reconnects(conn, 999, max_reconnects=3) is False


def test_stop_and_reset_closes_the_program_hides_the_image_and_keeps_the_program_theme(conn):
    program_id = programs.start(conn, now=1000, operator_email="a@b.c", theme="papel")
    turn_id = conn.execute(
        "INSERT INTO turnos (created_at, operator_email, instructions_hash, programa_id)"
        " VALUES (1000, 'a@b.c', 'x', ?)",
        (program_id,),
    ).lastrowid
    image_id = conn.execute(
        "INSERT INTO imagenes (turno_id, created_at, file, description) VALUES (?, 1000, 'a.webp', 'x')",
        (turn_id,),
    ).lastrowid
    # El overlay quedó con OTRO tema puesto (POST /estudio/estado es independiente) y
    # una imagen mostrada: los dos tienen que resetearse, y el tema que sobrevive es
    # el del PROGRAMA (papel), no el que el overlay tuviera (noche).
    programs.set_state(conn, state="speaking", words=["hola"], theme="noche", now=1500)
    registry.set_overlay_image(conn, image_id, now=1500)

    programs.stop_and_reset(conn, program_id, now=2000, audio_seconds=60, cost_usd="0.05")

    row = programs.get(conn, program_id)
    assert (row["ended_at"], row["audio_seconds"], row["cost_usd"]) == (2000, 60, "0.05")
    result = programs.state(conn)
    assert result["state"] == "idle" and result["words"] == [] and result["imagen"] is None
    assert result["theme"] == "papel"  # el del programa, no "noche" (el del overlay)
    assert registry.image(conn, image_id)["hidden_at"] == 2000


def test_stop_and_reset_is_not_idempotent_a_second_call_raises(conn):
    program_id = programs.start(conn, now=1000, operator_email="a@b.c", theme="noche")
    programs.stop_and_reset(conn, program_id, now=1500, audio_seconds=1, cost_usd="0")
    with pytest.raises(ValueError, match="ya está detenido"):
        programs.stop_and_reset(conn, program_id, now=1600, audio_seconds=2, cost_usd="0.1")
