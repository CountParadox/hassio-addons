"""A stand-in for UniFi Protect and for the doorbell's button, for CI.

It speaks just enough of the camera protocol to check that the bridge adopts,
sends video and a snapshot, and rings. It says nothing about a real console.

Usage: fake_protect.py <own address> <certificate.pem>
"""

import asyncio
import json
import ssl
import sys
import time

from aiohttp import web

ME, CERT = sys.argv[1:3]
RING_LOGIN = ("ringer", "-ring pw")
camera = {"mac": ""}
received = {}
tasks = []
started = time.time()


def say(*parts):
    print("PROTECT", *parts, flush=True)


async def video(name, reader, writer):  # dropping the writer closes the stream
    while chunk := await reader.read(65536):
        before = received.get(name, 0)
        if not before:
            say(name, "starts with", chunk[:3])
        received[name] = before + len(chunk)
        if before < 300_000 <= received[name]:
            say(name, "is flowing")


async def camera_socket(request):
    ws = web.WebSocketResponse(protocols=["secure_transfer"])
    await ws.prepare(request)
    count = 0

    async def send(name, payload, answer=True):
        nonlocal count
        count += 1
        await ws.send_json(
            {
                "from": "UniFiVideo", "to": "ubnt_avclient", "functionName": name,
                "messageId": count, "inResponseTo": 0, "responseExpected": answer,
                "payload": payload,
            }
        )  # fmt: skip

    async def ask_for_snapshot():
        await asyncio.sleep(10)
        await send(
            "GetRequest",
            {"what": "snapshot", "uri": f"https://{ME}/snapshot", "formFields": {}},
        )

    async for message in ws:
        data = json.loads(message.data)
        if data["functionName"] != "ubnt_avclient_hello":
            continue
        hello = data["payload"]
        camera["mac"] = hello["mac"]
        say("adopted", hello["name"], "doorbell", hello["features"].get("doorbell"))
        await send("ubnt_avclient_hello", {"controllerVersion": "7.3.70"}, False)
        await send("ubnt_avclient_paramAgreement", {})
        await send("ChangeTalkbackSettings", {"bindPort": 7004})
        channels = {
            f"video{i}": {
                "avSerializer": {
                    "destinations": [f"tcp://{ME}:{7549 + i}"],
                    "parameters": {"streamName": f"stream{i}"},
                }
            }
            for i in (1, 2, 3)
        }
        await send("ChangeVideoSettings", {"video": channels})
        tasks.append(asyncio.create_task(ask_for_snapshot()))
    return ws


async def snapshot(request):
    picture = (await request.post())["payload"].file.read()
    say("got a snapshot", picture[:2] == b"\xff\xd8")
    return web.Response()


async def login(request):
    body = await request.json()
    good = (body["username"], body["password"]) == RING_LOGIN
    response = web.json_response({}, status=200 if good else 401)
    response.headers["X-CSRF-Token"] = "csrf"
    response.set_cookie("TOKEN", "session")
    return response


async def cameras(request):
    return web.json_response([{"id": "camera1", "mac": camera["mac"]}])


async def ring(request):
    body = await request.json()
    ok = body["camera_id"] == "camera1" and "TOKEN" in request.cookies
    say("rang", body["action"], ok and request.headers.get("X-CSRF-Token") == "csrf")
    return web.json_response({})


async def button(request):
    """The doorbell's own GetEvents call: pressed for a moment after 25 s."""
    pressed = 25 < time.time() - started < 28
    return web.json_response([{"value": {"visitor": {"alarm_state": int(pressed)}}}])


async def main():
    app = web.Application(client_max_size=10**8)
    app.add_routes(
        [
            web.get("/camera/1.0/ws", camera_socket),
            web.post("/snapshot", snapshot),
            web.post("/api/auth/login", login),
            web.get("/proxy/protect/api/cameras", cameras),
            web.post("/proxy/protect/api/events/access/action", ring),
            web.get("/cgi-bin/api.cgi", button),
        ]
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(CERT)
    runner = web.AppRunner(app)
    await runner.setup()
    for port in (443, 7442):
        await web.TCPSite(runner, "0.0.0.0", port, ssl_context=tls).start()
    for i in (1, 2, 3):
        await asyncio.start_server(
            lambda r, w, name=f"video{i}": video(name, r, w), "0.0.0.0", 7549 + i
        )
    say("ready")
    await asyncio.Event().wait()


asyncio.run(main())
