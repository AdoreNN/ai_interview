from tests.test_sessions import VALID_SESSION, auth, register


def create_session(client, token: str) -> dict:
    response = client.post("/api/v1/sessions", json=VALID_SESSION, headers=auth(token))
    assert response.status_code == 201
    return response.json()


def test_interview_runs_to_completion_and_persists_state(client):
    user = register(client, "candidate@example.com")
    token = user["access_token"]
    session = create_session(client, token)

    started = client.post(
        f"/api/v1/sessions/{session['id']}/interview/start", headers=auth(token)
    )
    assert started.status_code == 200
    assert started.json()["status"] == "in_progress"
    assert started.json()["current_question"]
    assert started.json()["messages"][-1]["role"] == "assistant"
    assert started.json()["messages"][-1]["content"].startswith("Здравствуйте.")

    resumed = client.get(
        f"/api/v1/sessions/{session['id']}/interview", headers=auth(token)
    )
    assert resumed.status_code == 200
    assert resumed.json()["messages"] == started.json()["messages"]

    turn = started
    questions = [started.json()["current_question"]]
    for _ in range(30):
        turn = client.post(
            f"/api/v1/sessions/{session['id']}/interview/answer",
            headers=auth(token),
            json={"answer": "Я разобрал проблему, измерил результат и обсудил его с командой."},
        )
        assert turn.status_code == 200
        if turn.json()["status"] == "completed":
            break

        questions.append(turn.json()["current_question"])

    assert len(questions) == len(set(questions)) == 10
    body = turn.json()
    assert body["status"] == "completed"
    assert body["current_question"] is None
    assert body["final_feedback"]["skill_averages"]
    # stub всегда переходит к новой теме: 3 + 4 + 3 темы по умолчанию
    assert len(body["evaluation_log"]) == 10

    retrieved = client.get(
        f"/api/v1/sessions/{session['id']}", headers=auth(token)
    ).json()
    assert retrieved["status"] == "completed"
    assert retrieved["interview_started"] is True


def test_interview_enforces_lifecycle_and_ownership(client):
    owner = register(client, "flow-owner@example.com")
    outsider = register(client, "flow-outsider@example.com")
    session = create_session(client, owner["access_token"])

    before_start = client.post(
        f"/api/v1/sessions/{session['id']}/interview/answer",
        headers=auth(owner["access_token"]),
        json={"answer": "Ответ"},
    )
    foreign = client.post(
        f"/api/v1/sessions/{session['id']}/interview/start",
        headers=auth(outsider["access_token"]),
    )
    first = client.post(
        f"/api/v1/sessions/{session['id']}/interview/start",
        headers=auth(owner["access_token"]),
    )
    duplicate = client.post(
        f"/api/v1/sessions/{session['id']}/interview/start",
        headers=auth(owner["access_token"]),
    )
    retrieve_before_start = client.get(
        f"/api/v1/sessions/{session['id']}/interview",
        headers=auth(outsider["access_token"]),
    )

    assert before_start.status_code == 409
    assert foreign.status_code == 404
    assert first.status_code == 200
    assert duplicate.status_code == 409
    assert retrieve_before_start.status_code == 404


def test_interview_audio_uses_saved_assistant_message(client, monkeypatch):
    owner = register(client, "audio-owner@example.com")
    outsider = register(client, "audio-outsider@example.com")
    headers = auth(owner["access_token"])
    session = create_session(client, owner["access_token"])
    path = f"/api/v1/sessions/{session['id']}/interview"
    first_turn = client.post(f"{path}/start", headers=headers).json()
    client.post(f"{path}/answer", headers=headers, json={"answer": "Мой ответ"})

    spoken = []

    def synthesize(text):
        spoken.append(text)
        return b"test audio"

    monkeypatch.setattr("app.api.routes.interviews.synthesize", synthesize)
    audio_path = f"{path}/messages/0/audio"
    assert client.get(audio_path, headers=auth(outsider["access_token"])).status_code == 404
    assert client.get(f"{path}/messages/1/audio", headers=headers).status_code == 404

    audio = client.get(audio_path, headers=headers)
    assert audio.status_code == 200
    assert audio.headers["content-type"] == "audio/wav"
    assert audio.content == b"test audio"
    assert spoken == [first_turn["messages"][0]["content"]]


def test_transcription_is_editable_and_owner_only(client, monkeypatch):
    owner = register(client, "speech-owner@example.com")
    outsider = register(client, "speech-outsider@example.com")
    headers = auth(owner["access_token"])
    session = create_session(client, owner["access_token"])
    path = f"/api/v1/sessions/{session['id']}/interview"
    client.post(f"{path}/start", headers=headers)
    monkeypatch.setattr("app.api.routes.interviews.transcribe", lambda audio: "Ответ из записи")
    file = {"file": ("response.webm", b"test audio", "audio/webm")}
    assert client.post(f"{path}/transcribe", headers=auth(outsider["access_token"]), files=file).status_code == 404
    response = client.post(f"{path}/transcribe", headers=headers, files=file)
    assert response.status_code == 200 and response.json() == {"text": "Ответ из записи"}
    state = client.get(path, headers=headers).json()
    assert len(state["messages"]) == 1
