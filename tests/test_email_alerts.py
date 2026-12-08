"""Job alert email connector tests. All data is fictitious; nothing leaves the machine."""

import imaplib
from datetime import UTC, date, datetime
from email.message import EmailMessage
from pathlib import Path

import pytest

from jobsearch.core.models import Modality
from jobsearch.db import PostingRepository, connect
from jobsearch.sources import email_alerts
from jobsearch.sources.common import ingest
from jobsearch.sources.email_alerts import (
    AlertsConfig,
    EmailAlertsClient,
    FetchReport,
    describe,
    find_jobs,
    job_link,
    load_alerts_config,
    parse_message,
    to_posting,
)

LINKEDIN_FROM = "LinkedIn <messages-noreply@linkedin.com>"
LABORUM_FROM = "Laborum <alertas@mail.laborum.cl>"
DATE = "Sat, 05 Dec 2026 09:00:00 -0300"
T0 = datetime(2026, 12, 5, 12, 0, tzinfo=UTC)

# Layout of LinkedIn's job emails (2026): a company card, then job cards whose every line
# (title, "Company · Location (Modality)", "Ver") is its own link to the posting, then a footer.
LINKEDIN_HTML = """<html><head><title>LinkedIn</title><style>.card { color: #000 }</style></head>
<body><table>
<tr><td><h2>Desarrollador: Acme Andes y Datos del Sur buscan personal</h2></td></tr>
<tr><td><a href="https://www.linkedin.com/comm/jobs/search/?f_C=1234&amp;trk=eml">12 mil seguidores</a>
  <a href="https://www.linkedin.com/comm/jobs/search/?f_C=1234&amp;trk=eml">Ver anuncios de empleo</a></td></tr>
<tr><td>Personas con cargos similares han solicitado estos empleos</td></tr>
<tr><td>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=abc%3D%3D&amp;refId=x1">
    <img alt="Acme Andes" src="https://media.example.com/logo.png"></a>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=abc%3D%3D&amp;refId=x1">
    Python Developer</a>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=abc%3D%3D&amp;refId=x1">
    Acme Andes &middot; Santiago, Región Metropolitana, Chile (En remoto)</a>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=abc%3D%3D&amp;refId=x1">Ver</a>
</td></tr>
<tr><td>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000002/?trackingId=def">Data Engineer</a>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000002/?trackingId=def">Datos del Sur &middot; Los Andes, Valparaíso, Chile (Híbrido)</a>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000002/?trackingId=def">Ver</a>
</td></tr>
<tr><td>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=again">Python Developer</a>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=again">Acme Andes &middot; Santiago</a>
</td></tr>
<tr><td><a href="https://www.linkedin.com.phish.example/jobs/view/4100000099/">Too good</a>
  <a href="https://www.linkedin.com.phish.example/jobs/view/4100000099/">Fake Corp</a></td></tr>
<tr><td>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000003/">QA Analyst</a>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000003/">Pruebas Ltda &middot; Valparaíso, Chile (Presencial)</a>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000003/">Ver</a>
</td></tr>
<tr><td>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000004/">Backend Engineer</a>
  <a href="https://www.linkedin.com/comm/jobs/view/4100000004/">Ver</a>
</td></tr>
<tr><td>Mejora tus recomendaciones</td></tr>
<tr><td>Actualiza tu experiencia para recibir información relevante.
  <a href="https://www.linkedin.com/comm/in/me/edit/">Actualizar perfil</a></td></tr>
</table></body></html>"""  # noqa: E501

LINKEDIN_TEXT = """Desarrollador: Acme Andes y Datos del Sur buscan personal

12 mil seguidores
Ver anuncios de empleo: https://www.linkedin.com/comm/jobs/search/?f_C=1234

Personas con cargos similares han solicitado estos empleos
----------------------------------------
Python Developer
Acme Andes · Santiago, Chile (En remoto)
Ver
https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=abc

Data Engineer
Datos del Sur · Los Andes, Chile
Ver
https://www.linkedin.com/comm/jobs/view/4100000002/?trackingId=def


----------------------------------------
Actualizar perfil: https://www.linkedin.com/comm/in/me/edit/
"""

LABORUM_HTML = """<html><body>
<h2>Nuevos empleos para tu alerta</h2>
<div>
  <a href="https://www.laborum.cl/empleos/desarrollador-python-acme-andes-1117000001.html?utm_source=alerta&amp;utm_medium=email">Desarrollador Python</a>
  <p>Acme Andes</p><p>Santiago, Región Metropolitana</p><p>Remoto</p>
  <a href="https://www.laborum.cl/empleos/desarrollador-python-acme-andes-1117000001.html?utm_source=alerta">Postularme</a>
</div>
<div>
  <a href="https://laborum.cl/empleos/analista-de-datos-datos-del-sur-1117000002.html">Analista de Datos</a>
  <p>Datos del Sur</p><p>Los Andes</p>
</div>
<div><a href="https://www.laborum.cl/empresas">Ver empresas</a></div>
</body></html>"""  # noqa: E501


def alert(
    sender: str = LINKEDIN_FROM,
    html: str | None = LINKEDIN_HTML,
    text: str | None = None,
    sent: str = DATE,
) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "someone@example.com"
    msg["Subject"] = "Job alert"
    msg["Date"] = sent
    if text:
        msg.set_content(text)
    if html:
        if text:
            msg.add_alternative(html, subtype="html")
        else:
            msg.set_content(html, subtype="html")
    if not text and not html:
        msg.set_content("Hello! Read our tips for your next interview.")
    return msg.as_bytes()


def postings_of(raw: bytes, source: str = "linkedin"):
    message = parse_message(raw)
    return [to_posting(source, job, None, T0) for job in find_jobs(source, message)]


# CA-02: LinkedIn alerts ----------------------------------------------------


@pytest.mark.parametrize(
    ("source", "href", "expected"),
    [
        (
            "linkedin",
            "https://www.linkedin.com/comm/jobs/view/4100000001/?trackingId=a&refId=b",
            ("https://www.linkedin.com/jobs/view/4100000001/", "4100000001"),
        ),
        (
            "linkedin",
            "https://cl.linkedin.com/jobs/view/python-developer-at-acme-4100000009?trk=x",
            ("https://www.linkedin.com/jobs/view/4100000009/", "4100000009"),
        ),
        ("linkedin", "https://www.linkedin.com/comm/jobs/search?keywords=python", None),
        ("linkedin", "https://www.linkedin.com.phish.example/jobs/view/4100000001/", None),
        ("laborum", "https://www.linkedin.com/jobs/view/4100000001/", None),
        (
            "laborum",
            "https://www.laborum.cl/empleos/desarrollador-python-1117000001.html?utm_source=a",
            ("https://www.laborum.cl/empleos/desarrollador-python-1117000001.html", "1117000001"),
        ),
    ],
)
def test_job_link(source, href, expected):
    assert job_link(source, href) == expected


def test_linkedin_alert_maps_every_field():
    message = parse_message(alert())
    jobs = find_jobs("linkedin", message)
    assert [j.external_id for j in jobs] == ["4100000001", "4100000002", "4100000003", "4100000004"]

    first = to_posting("linkedin", jobs[0], datetime(2026, 12, 5, 12, tzinfo=UTC), T0)
    assert first.source == "linkedin"
    assert first.external_id == "4100000001"
    assert str(first.url) == "https://www.linkedin.com/jobs/view/4100000001/"
    assert first.title == "Python Developer"
    assert first.company == "Acme Andes"
    assert first.location == "Santiago, Región Metropolitana, Chile"
    assert first.modality is Modality.REMOTE
    assert first.description == ""
    assert first.skills == []
    assert first.published_at == datetime(2026, 12, 5, 12, tzinfo=UTC)

    second = to_posting("linkedin", jobs[1], None, T0)
    assert (second.title, second.company, second.location, second.modality) == (
        "Data Engineer",
        "Datos del Sur",
        "Los Andes, Valparaíso, Chile",
        Modality.HYBRID,
    )
    third = to_posting("linkedin", jobs[2], None, T0)
    assert (third.company, third.location, third.modality) == (
        "Pruebas Ltda",
        "Valparaíso, Chile",
        Modality.ONSITE,
    )


def test_job_without_company_is_rejected():
    # The last card shows no company; the footer text after it must not be taken as one.
    jobs = find_jobs("linkedin", parse_message(alert()))
    backend = next(j for j in jobs if j.external_id == "4100000004")
    with pytest.raises(ValueError, match="4100000004"):
        to_posting("linkedin", backend, None, T0)


def test_plain_text_alert_is_read_when_there_is_no_html():
    postings = postings_of(alert(html=None, text=LINKEDIN_TEXT))
    assert [(p.title, p.company, p.location, p.modality) for p in postings] == [
        ("Python Developer", "Acme Andes", "Santiago, Chile", Modality.REMOTE),
        ("Data Engineer", "Datos del Sur", "Los Andes, Chile", None),
    ]


@pytest.mark.parametrize(
    ("details", "expected"),
    [
        (["Acme · Santiago, Chile (Remote)"], ("Acme", "Santiago, Chile", Modality.REMOTE)),
        (["Acme · Santiago (Full-time)"], ("Acme", "Santiago (Full-time)", None)),
        (["Promoted", "Acme", "Santiago", "Presencial"], ("Acme", "Santiago", Modality.ONSITE)),
        (["Acme", "x" * 120], ("Acme", None, None)),
        (["Easy Apply"], (None, None, None)),
    ],
)
def test_describe(details, expected):
    assert describe(details) == expected


# CA-03: Laborum alerts -----------------------------------------------------


def test_laborum_alert_maps_every_field():
    postings = postings_of(alert(sender=LABORUM_FROM, html=LABORUM_HTML), source="laborum")
    assert [(p.source, p.external_id, str(p.url)) for p in postings] == [
        (
            "laborum",
            "1117000001",
            "https://www.laborum.cl/empleos/desarrollador-python-acme-andes-1117000001.html",
        ),
        (
            "laborum",
            "1117000002",
            "https://www.laborum.cl/empleos/analista-de-datos-datos-del-sur-1117000002.html",
        ),
    ]
    first, second = postings
    assert (first.title, first.company, first.location, first.modality) == (
        "Desarrollador Python",
        "Acme Andes",
        "Santiago, Región Metropolitana",
        Modality.REMOTE,
    )
    assert (second.title, second.company, second.location) == (
        "Analista de Datos",
        "Datos del Sur",
        "Los Andes",
    )


# CA-01 and CA-04: reading the mailbox -------------------------------------


class FakeIMAP:
    """Minimal IMAP4 stand-in: Gmail-like FROM substring search, records every command."""

    def __init__(self, messages: dict[int, bytes], *, login_ok=True, folder_ok=True):
        self.messages = messages
        self.login_ok = login_ok
        self.folder_ok = folder_ok
        self.calls: list[tuple] = []

    def login(self, user, password):
        self.calls.append(("LOGIN", user))
        if not self.login_ok:
            raise imaplib.IMAP4.error("[AUTHENTICATIONFAILED] Invalid credentials (Failure)")
        return "OK", [b"Success"]

    def select(self, mailbox, readonly=False):
        self.calls.append(("SELECT", mailbox, readonly))
        return ("OK", [b"3"]) if self.folder_ok else ("NO", [b"Unknown Mailbox"])

    def uid(self, command, *args):
        self.calls.append((command, *args))
        if command == "SEARCH":
            sender = args[1].strip('"')
            found = [
                str(uid).encode()
                for uid, raw in self.messages.items()
                if sender in str(parse_message(raw)["From"]).lower()
            ]
            return "OK", [b" ".join(found)]
        if command == "FETCH":
            uid = int(args[0])
            raw = self.messages[uid]
            return "OK", [(f"{uid} (UID {uid} BODY[] {{{len(raw)}}}".encode(), raw), b")"]
        raise AssertionError(f"unexpected IMAP command {command}")

    def logout(self):
        self.calls.append(("LOGOUT",))
        return "BYE", [b""]


def make_client(imap: FakeIMAP, **kwargs) -> EmailAlertsClient:
    return EmailAlertsClient(
        "imap.example.com",
        "someone@example.com",
        "app-password-123",
        imap_factory=lambda host, port: imap,
        today=lambda: date(2026, 12, 5),
        **kwargs,
    )


def test_mailbox_is_read_only_and_messages_are_never_modified():
    imap = FakeIMAP({1: alert(), 2: alert(sender=LABORUM_FROM, html=LABORUM_HTML)})
    with make_client(imap, folder="Job alerts") as client:
        postings = list(client.fetch(AlertsConfig(since_days=7)))
    assert len(postings) == 5

    assert imap.calls[0] == ("LOGIN", "someone@example.com")
    assert imap.calls[1] == ("SELECT", '"Job alerts"', True)
    searches = [c for c in imap.calls if c[0] == "SEARCH"]
    assert searches == [
        ("SEARCH", "FROM", '"linkedin.com"', "SINCE", "28-Nov-2026"),
        ("SEARCH", "FROM", '"laborum.cl"', "SINCE", "28-Nov-2026"),
    ]
    fetches = [c for c in imap.calls if c[0] == "FETCH"]
    assert fetches and all(c[2] == "(BODY.PEEK[])" for c in fetches)
    assert {c[0] for c in imap.calls} == {"LOGIN", "SELECT", "SEARCH", "FETCH", "LOGOUT"}
    assert imap.calls[-1] == ("LOGOUT",)


def test_login_failure_never_shows_the_password():
    with (
        make_client(FakeIMAP({}, login_ok=False)) as client,
        pytest.raises(ValueError, match="IMAP login failed") as error,
    ):
        list(client.fetch(AlertsConfig()))
    assert "app-password-123" not in str(error.value)
    assert "app-password-123" not in repr(client)


def test_unreachable_server_and_missing_folder_are_reported():
    def refuse(host, port):
        raise ConnectionRefusedError("connection refused")

    client = EmailAlertsClient("imap.example.com", "u", "p", imap_factory=refuse)
    with pytest.raises(ValueError, match="cannot connect to IMAP server imap.example.com"):
        list(client.fetch(AlertsConfig()))
    with (
        make_client(FakeIMAP({}, folder_ok=False), folder="Nope") as client,
        pytest.raises(ValueError, match="IMAP folder 'Nope' not found"),
    ):
        list(client.fetch(AlertsConfig()))


def test_foreign_empty_and_broken_emails_are_skipped_and_counted():
    broken = (
        b"From: LinkedIn <messages-noreply@linkedin.com>\r\n"
        b"Date: " + DATE.encode() + b"\r\n"
        b'Content-Type: text/html; charset="x-unknown-charset"\r\n\r\n'
        b"<p>???</p>\r\n"
    )
    imap = FakeIMAP(
        {
            1: alert(),
            2: alert(sender="Jobs <messages-noreply@linkedin.com.phish.example>"),
            3: alert(sender=LABORUM_FROM, html=None),
            4: broken,
        }
    )
    report = FetchReport()
    with make_client(imap) as client:
        postings = list(client.fetch(AlertsConfig(), report))
    assert {p.external_id for p in postings} == {"4100000001", "4100000002", "4100000003"}
    assert report.emails == 3  # the foreign sender is not a LinkedIn alert
    assert report.emails_without_jobs == 2
    assert report.jobs_seen == 4
    assert report.by_source == {"linkedin": 4}
    assert len(report.skipped) == 2  # the broken email and the job without company
    assert any("email 4" in s for s in report.skipped)


def test_job_in_several_emails_is_yielded_once_from_the_newest():
    older = alert(sent="Thu, 03 Dec 2026 09:00:00 -0300")
    newer = alert(sent="Sat, 05 Dec 2026 09:00:00 -0300")
    report = FetchReport()
    with make_client(FakeIMAP({1: older, 2: newer})) as client:
        postings = list(client.fetch(AlertsConfig(), report))
    assert len(postings) == 3
    assert all(p.published_at == datetime(2026, 12, 5, 12, tzinfo=UTC) for p in postings)
    assert report.emails == 2 and report.jobs_seen == 4


def test_max_messages_reads_only_the_newest_emails():
    imap = FakeIMAP({1: alert(), 2: alert(sender=LABORUM_FROM, html=LABORUM_HTML)})
    report = FetchReport()
    with make_client(imap) as client:
        postings = list(client.fetch(AlertsConfig(max_messages=1), report))
    assert {p.source for p in postings} == {"laborum"}
    assert report.emails == 1


# CA-05: storage ------------------------------------------------------------


def test_second_run_refreshes_instead_of_duplicating(tmp_path):
    conn = connect(tmp_path / "test.db")
    repo = PostingRepository(conn)
    imap = FakeIMAP({1: alert(), 2: alert(sender=LABORUM_FROM, html=LABORUM_HTML)})
    with make_client(imap) as client:
        first = ingest(client.fetch(AlertsConfig()), repo.save)
        again = ingest(client.fetch(AlertsConfig()), repo.save)
    stored = repo.get(1)
    conn.close()
    assert (first.created, first.refreshed) == (5, 0)
    assert (again.created, again.refreshed) == (0, 5)
    assert stored is not None and stored.times_seen == 2


# CA-06: configuration and command -----------------------------------------


def test_alerts_config_defaults_without_file(tmp_path):
    config = load_alerts_config(tmp_path / "missing.yaml")
    assert config == AlertsConfig()
    assert config.senders == {
        "linkedin": ("linkedin.com",),
        "laborum": ("laborum.cl",),
    }
    assert (config.since_days, config.max_messages) == (7, 200)


def test_alerts_config_from_file(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_text(
        "sources:\n  email_alerts:\n    since_days: 3\n"
        "    senders:\n      linkedin: [JobAlerts-NoReply@LinkedIn.com]\n      laborum: []\n",
        encoding="utf-8",
    )
    config = load_alerts_config(path)
    assert config.since_days == 3
    assert config.senders == {"linkedin": ("jobalerts-noreply@linkedin.com",), "laborum": ()}
    assert config.source_of("LinkedIn <jobalerts-noreply@linkedin.com>") == "linkedin"
    assert config.source_of(LINKEDIN_FROM) is None  # an address matches only itself


@pytest.mark.parametrize(
    ("section", "message"),
    [
        ("    nope: 1\n", "unknown keys"),
        ("    senders:\n      indeed: [indeed.com]\n", "unknown sources"),
        ("    senders:\n      linkedin: []\n      laborum: []\n", "at least one sender"),
        ("    senders:\n      linkedin: ['x\" OR ALL']\n", "invalid sender"),
        ("    since_days: 0\n", "since_days"),
    ],
)
def test_invalid_alerts_config_is_rejected(tmp_path, section, message):
    path = tmp_path / "config.yaml"
    path.write_text("sources:\n  email_alerts:\n" + section, encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        load_alerts_config(path)


@pytest.mark.parametrize(
    ("from_header", "expected"),
    [
        (LINKEDIN_FROM, "linkedin"),
        ("Fake <messages-noreply@linkedin.com.phish.example>", None),
        (LABORUM_FROM, "laborum"),
        ("Fake <alertas@notlaborum.cl>", None),
    ],
)
def test_source_of(from_header, expected):
    assert AlertsConfig().source_of(from_header) == expected


def test_example_config_is_valid():
    example = Path(__file__).resolve().parents[1] / "config.example.yaml"
    config = load_alerts_config(example)
    assert config.senders["linkedin"] and config.senders["laborum"]


@pytest.fixture
def cli_env(monkeypatch, tmp_path):
    from jobsearch.sources import __main__ as cli

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DB_PATH", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("CONFIG_PATH", str(tmp_path / "missing.yaml"))
    monkeypatch.setenv("IMAP_HOST", "imap.example.com")
    monkeypatch.setenv("IMAP_USER", "someone@example.com")
    monkeypatch.setenv("IMAP_PASSWORD", "app-password-123")
    imap = FakeIMAP({1: alert(), 2: alert(sender=LABORUM_FROM, html=LABORUM_HTML)})

    def fake_client(*, host, user, password, folder):
        assert (host, user, password, folder) == (
            "imap.example.com",
            "someone@example.com",
            "app-password-123",
            "INBOX",
        )
        return make_client(imap)

    monkeypatch.setattr(email_alerts, "EmailAlertsClient", fake_client)
    return cli


def test_cli_stores_alert_jobs_and_credits_both_sources(cli_env, tmp_path, capsys):
    assert cli_env.main(["alerts"]) == 0
    out = capsys.readouterr().out
    assert "Source: LinkedIn and Laborum job alert emails" in out
    assert "https://www.linkedin.com" in out and "https://www.laborum.cl" in out
    assert "Emails read: 2 | without jobs: 0 | jobs seen: 6 (LinkedIn: 4, Laborum: 2)" in out
    assert "New: 5" in out
    assert "Skipped (invalid data): 1" in out
    assert "app-password-123" not in out

    conn = connect(tmp_path / "jobs.db")
    sources = conn.execute("SELECT source, COUNT(*) FROM postings GROUP BY source").fetchall()
    conn.close()
    assert sorted(tuple(row) for row in sources) == [("laborum", 2), ("linkedin", 3)]


def test_cli_rejects_options_that_do_not_apply(cli_env, capsys):
    for option in (["--query", "python"], ["--max-pages", "2"], ["--category", "remote-jobs"]):
        assert cli_env.main(["alerts", *option]) == 1
        assert f"{option[0]} does not apply to alerts" in capsys.readouterr().err


def test_cli_names_missing_credentials_without_values(cli_env, monkeypatch, capsys):
    monkeypatch.delenv("IMAP_HOST")
    monkeypatch.delenv("IMAP_PASSWORD")
    assert cli_env.main(["alerts"]) == 1
    err = capsys.readouterr().err
    assert "set IMAP_HOST, IMAP_PASSWORD in .env" in err
    assert "someone@example.com" not in err
