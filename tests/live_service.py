"""A loopback Web PubSub stand-in for the real SDK's signed send and browser connection."""
import asyncio
from concurrent.futures import Future
from contextlib import contextmanager
import secrets
import socket
from threading import Thread

from aiohttp import web
import jwt


class Service:
    def __init__(self):
        self.key = secrets.token_hex(32)
        self.hub = 'conversations_test'
        self.sockets = set()
        self.connections = 0
        self.allow_connections = True
        self.allow_send = True
        self.notices = []
        self.ready = Future()

    def verify(self, token, audience):
        try:
            return jwt.decode(token, self.key, algorithms=['HS256'], audience=audience, options={'require': ['exp', 'aud']})
        except jwt.InvalidTokenError:
            raise web.HTTPUnauthorized() from None

    async def client(self, request):
        claims = self.verify(request.query.get('access_token', ''), self.endpoint + request.path)
        if claims.get('role'):
            raise web.HTTPForbidden()
        self.connections += 1
        if not self.allow_connections:
            raise web.HTTPServiceUnavailable()
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        self.sockets.add(socket)
        try:
            async for _ in socket:
                await socket.close(code=1008)
        finally:
            self.sockets.discard(socket)
        return socket

    async def send(self, request):
        header = request.headers.get('Authorization', '')
        self.verify(header.removeprefix('Bearer '), self.endpoint + request.raw_path)
        if not self.allow_send:
            raise web.HTTPServiceUnavailable()
        body = await request.json()
        if not isinstance(body, dict) or set(body) != {'conversation'} or not isinstance(body['conversation'], str):
            raise web.HTTPBadRequest()
        self.notices.append(body)
        for socket in list(self.sockets):
            if not socket.closed:
                await socket.send_json(body)
        return web.Response(status=202)

    async def close_connections(self, request):
        header = request.headers.get('Authorization', '')
        self.verify(header.removeprefix('Bearer '), self.endpoint + request.raw_path)
        await self.disconnect()
        return web.Response(status=204)

    async def disconnect(self):
        await asyncio.gather(*(socket.close(code=1012) for socket in list(self.sockets)))

    def drop(self):
        asyncio.run_coroutine_threadsafe(self.disconnect(), self.loop).result(timeout=5)

    async def run(self):
        self.loop = asyncio.get_running_loop()
        self.stop = asyncio.Event()
        app = web.Application()
        app.router.add_get(f'/client/hubs/{self.hub}', self.client)
        app.router.add_post(f'/api/hubs/{self.hub}/:send', self.send)
        app.router.add_post(f'/api/hubs/{self.hub}/:closeConnections', self.close_connections)

        async def close(_app):
            await self.disconnect()

        app.on_shutdown.append(close)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        with socket.socket() as sock:
            try:
                sock.bind(('127.0.0.1', 0))
                sock.listen()
                self.endpoint = f'http://127.0.0.1:{sock.getsockname()[1]}'
                self.connection = f'Endpoint={self.endpoint};AccessKey={self.key};Version=1.0;'
                await web.SockSite(runner, sock).start()
                self.ready.set_result(None)
                await self.stop.wait()
            finally:
                await runner.cleanup()


@contextmanager
def live_service():
    service = Service()
    thread = Thread(target=lambda: asyncio.run(service.run()), daemon=True)
    thread.start()
    service.ready.result(timeout=5)
    try:
        yield service
    finally:
        service.loop.call_soon_threadsafe(service.stop.set)
        thread.join(timeout=5)
