"""A Minecraft 26.4.1 client with just enough Simple Voice Chat (compatibility version 20) to test
the plugin against a real server. It shares no code with the plugin, so a mistake in the plugin's
wire format can't hide in the test."""

import hashlib
import os
import socket
import struct
import threading
import time
import uuid

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

PROTOCOL = 779
CHANNELS = ["secret", "state", "states", "remove_state", "add_group", "remove_group", "joined_group", "add_category", "remove_category"]

# Packet IDs, as places in the protocol's lists.
LOGIN_FINISHED, SETUP_COMPRESSION = 2, 3
CONF = {"custom_payload": 1, "disconnect": 2, "finish": 3, "keep_alive": 4, "ping": 5, "packs": 15}


def varint(n):
    out = b""
    n &= 0xFFFFFFFF
    while True:
        if n < 128:
            return out + bytes([n])
        out += bytes([n & 127 | 128])
        n >>= 7


def text(s):
    b = s.encode()
    return varint(len(b)) + b


class Buf:
    def __init__(self, data):
        self.data, self.at = data, 0

    def take(self, n):
        if self.at + n > len(self.data):
            raise EOFError
        self.at += n
        return self.data[self.at - n:self.at]

    def varint(self):
        v = 0
        for i in range(5):
            b = self.take(1)[0]
            v |= (b & 127) << 7 * i
            if b < 128:
                return v
        raise ValueError("varint")

    def num(self, fmt):
        return struct.unpack(">" + fmt, self.take(struct.calcsize(">" + fmt)))[0]

    def text(self):
        return self.take(self.varint()).decode()

    def uuid(self):
        return uuid.UUID(bytes=self.take(16))

    def left(self):
        return len(self.data) - self.at


class Client:
    def __init__(self, name, port, ids, version=20, modded=True):
        self.name, self.ids, self.version, self.modded = name, ids, version, modded
        # The UUID an offline-mode server gives a name.
        self.id = uuid.UUID(bytes=hashlib.md5(b"OfflinePlayer:" + name.encode()).digest(), version=3)
        self.sock = socket.create_connection(("127.0.0.1", port), 10)
        self.lock = threading.Lock()
        self.payloads, self.sounds, self.chat = [], [], []
        self.states, self.groups = {}, {}
        self.secret = self.udp = self.closed = None
        self.voice_up = False
        self.secrets = 0
        self.sequence = 0
        self.pong = True
        self.placed = threading.Event()
        self.state = "login"
        self.send(0, varint(PROTOCOL) + text("127.0.0.1") + struct.pack(">H", port) + varint(2))
        self.send(0, text(name) + self.id.bytes)
        threading.Thread(target=self.run, daemon=True).start()

    # --- the game connection ---

    def send(self, packet, body=b""):
        data = varint(packet) + body
        with self.lock:
            self.sock.sendall(varint(len(data)) + data)

    def exact(self, n):
        out = b""
        while len(out) < n:
            got = self.sock.recv(n - len(out))
            if not got:
                raise EOFError
            out += got
        return out

    def run(self):
        try:
            while True:
                size = shift = 0
                while True:
                    b = self.exact(1)[0]
                    size |= (b & 127) << shift
                    shift += 7
                    if b < 128:
                        break
                r = Buf(self.exact(size))
                self.packet(r.varint(), r)
        except (EOFError, OSError) as e:
            self.closed = self.closed or repr(e)

    def packet(self, n, r):
        if self.state == "login":
            if n == LOGIN_FINISHED:
                self.send(3)
                self.state = "configuration"
                self.send(0, text("en_us") + bytes([4]) + varint(0) + b"\x01\x7f" + varint(1) + b"\x00\x01" + varint(0))
            else:
                self.closed = f"login packet {n}: {r.data[:200]}"
        elif self.state == "configuration":
            if n == CONF["packs"]:
                self.send(7, varint(1) + text("minecraft") + text("core") + text("26.4.1"))
            elif n == CONF["finish"]:
                self.send(3)
                self.state = "play"
                if self.modded:
                    self.payload("minecraft:register", b"\0".join(b"voicechat:" + c.encode() for c in CHANNELS))
            elif n == CONF["keep_alive"]:
                self.send(4, r.take(8))
            elif n == CONF["ping"]:
                self.send(5, r.take(4))
            elif n == CONF["disconnect"]:
                self.closed = f"disconnected: {r.data[:200]}"
        else:
            name = self.ids["in"][n]
            if name == "keep_alive":
                self.play("keep_alive", r.take(8))
            elif name == "ping":
                self.play("pong", r.take(4))
            elif name == "player_position":
                teleport = r.varint()
                place = r.take(24)
                self.play("accept_teleportation", varint(teleport) + place + bytes(8))
                if not self.placed.is_set():
                    self.play("player_loaded")
                    self.placed.set()
            elif name == "chunk_batch_finished":
                self.play("chunk_batch_received", struct.pack(">f", 25))
            elif name == "custom_payload":
                self.got_payload(r.text(), r)
            elif name == "system_chat":
                self.chat.append(r.data)
            elif name == "disconnect":
                self.closed = f"disconnected: {r.data[:200]}"

    def play(self, name, body=b""):
        self.send(self.ids["out"].index(name), body)

    def payload(self, channel, data):
        self.play("custom_payload", text(channel) + data)

    def command(self, line):
        self.play("chat_command", text(line))

    def leave(self):
        self.sock.shutdown(socket.SHUT_RDWR)
        if self.udp:
            self.udp.close()

    # --- voice chat's payloads ---

    def request(self):
        self.payload("voicechat:request_secret", struct.pack(">i", self.version))

    def got_payload(self, channel, r):
        self.payloads.append(channel)
        if channel == "voicechat:secret":
            s = {"key": r.take(16), "port": r.num("i"), "id": r.uuid(), "codec": r.num("b"), "mtu": r.num("i"),
                 "distance": r.num("d"), "keep_alive": r.num("i"), "groups": r.num("?"), "host": r.text(), "recording": r.num("?")}
            assert r.left() == 0
            self.secret = s
            self.secrets += 1
            self.connect_voice()
        elif channel == "voicechat:state":
            self.one_state(r)
            assert r.left() == 0
        elif channel == "voicechat:states":
            self.states = {}
            for _ in range(r.num("i")):
                self.one_state(r)
            assert r.left() == 0
        elif channel == "voicechat:remove_state":
            self.states.pop(r.uuid(), None)
        elif channel == "voicechat:add_group":
            g = r.uuid()
            self.groups[g] = {"name": r.text(), "password": r.num("?"), "persistent": r.num("?"), "hidden": r.num("?"), "kind": r.num("h")}
            assert r.left() == 0
        elif channel == "voicechat:remove_group":
            self.groups.pop(r.uuid(), None)
        elif channel == "voicechat:joined_group":
            self.joined = (r.uuid() if r.num("?") else None, r.num("?"))
            assert r.left() == 0

    def one_state(self, r):
        disabled, disconnected, who, name = r.num("?"), r.num("?"), r.uuid(), r.text()
        self.states[who] = {"disabled": disabled, "disconnected": disconnected, "name": name, "group": r.uuid() if r.num("?") else None}

    # --- voice packets ---

    def connect_voice(self):
        self.voice_up = False
        if self.udp:
            self.udp.close()
        self.udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.udp.connect(("127.0.0.1", self.secret["port"]))
        self.udp.settimeout(0.5)
        self.proven = False
        threading.Thread(target=self.listen, args=(self.udp, self.secret), daemon=True).start()

    def seal(self, plain, key=None, who=None):
        iv = os.urandom(12)
        sealed = iv + AESGCM(key or self.secret["key"]).encrypt(iv, plain, None)
        return b"\xff" + (who or self.id).bytes + varint(len(sealed)) + sealed

    def voice(self, plain, **how):
        self.udp.send(self.seal(plain, **how))

    def listen(self, udp, secret):
        next_try = 0
        while self.udp is udp:
            if not self.voice_up and time.time() >= next_try:
                next_try = time.time() + 1
                try:
                    self.voice(b"\x09" if self.proven else b"\x05" + self.id.bytes + secret["key"])
                except OSError:
                    pass
            try:
                data = udp.recv(4096)
            except TimeoutError:
                continue
            except OSError:
                # Nothing listens there, or this socket is closed.
                if self.udp is not udp or udp.fileno() < 0:
                    return
                time.sleep(0.2)
                continue
            r = Buf(data)
            assert r.take(1) == b"\xff"
            sealed = r.take(r.varint())
            assert r.left() == 0
            try:
                self.heard(Buf(AESGCM(secret["key"]).decrypt(sealed[:12], sealed[12:], None)))
            except InvalidTag:
                self.sounds.append("sealed with another key")

    def heard(self, r):
        kind = r.num("b")
        if kind == 6:
            self.proven = True
            self.voice(b"\x09")
        elif kind == 10:
            self.voice_up = True
        elif kind == 8:
            if self.pong:
                self.voice(b"\x08")
        elif kind in (2, 3):
            s = {"kind": kind, "channel": r.uuid(), "sender": r.uuid(), "opus": r.take(r.varint()), "sequence": r.num("q"), "at": time.time()}
            if kind == 2:
                s["distance"] = r.num("f")
            s["flags"] = r.num("b")
            assert r.left() == 0
            self.sounds.append(s)

    def mic(self, opus=b"opus" * 30, whisper=False):
        self.sequence += 1
        self.voice(b"\x01" + varint(len(opus)) + opus + struct.pack(">q?", self.sequence, whisper))
