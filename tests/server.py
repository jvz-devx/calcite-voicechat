"""Runs a real Calcite server with the packed plugin, and plays through it with test clients.

    python3 tests/server.py CALCITE_BINARY [WORK_FOLDER]

Needs Python's `cryptography`, what `tools/package.sh --tests` packs and what scripts/setup.sh
fetches. Running it makes a server folder whose eula.txt says you agree to Minecraft's EULA."""

import pathlib
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import types
import uuid
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from client import Client, text  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent


def ids():
    src = (ROOT / "reference/calcite/src/protocol/ids.calx").read_text()
    lists = re.findall(r"return \[(.*?)\]", src[src.index("State.Play =>"):], re.S)
    return {way: re.findall(r'"([^"]+)"', names) for way, names in zip(("out", "in"), lists)}


IDS = ids()


def until(what, test, seconds=10):
    end = time.time() + seconds
    while time.time() < end:
        if test():
            return
        time.sleep(0.02)
    raise AssertionError(f"not within {seconds} s: {what}")


class Server:
    def __init__(self, binary, folder, number):
        self.game, self.voice = 25590 + number, 24590 + number
        self.binary, self.folder = pathlib.Path(binary).resolve(), folder
        (folder / "plugins" / "voicechat").mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / "dist/voicechat.calcite", folder / "plugins")
        shutil.copy(ROOT / "dist/taunt.calcite", folder / "plugins")
        (folder / "eula.txt").write_text("eula=true\n")
        (folder / "server.properties").write_text(
            f"server-port={self.game}\nserver-ip=127.0.0.1\nonline-mode=false\nlevel-type=minecraft\\:flat\nview-distance=4\n"
            "simulation-distance=4\nnetwork-compression-threshold=-1\nspawn-protection=0\nenforce-secure-profile=false\ngamemode=creative\n")
        (folder / "calcite.properties").write_text("heartbeat=false\n")
        (folder / "plugins/capabilities.toml").write_text('[plugins.voicechat]\ngrant = ["modded_clients", "udp_listen", "messaging"]\n'
                                                          '[plugins.taunt]\ngrant = ["messaging"]\n')
        self.config()
        self.lines = []

    def config(self, **more):
        values = {"port": self.voice, "bind_address": '"127.0.0.1"', **more}
        (self.folder / "plugins/voicechat/config.toml").write_text("".join(f"{k} = {v}\n" for k, v in values.items()))

    def start(self):
        self.lines.clear()
        self.p = subprocess.Popen([self.binary, "--nogui"], cwd=self.folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True, bufsize=1)
        threading.Thread(target=self.read, daemon=True).start()
        until("the server to start", lambda: self.said("Done ("), 180)

    def read(self):
        for line in self.p.stdout:
            self.lines.append(line.rstrip())

    def said(self, what, after=0):
        return any(what in line for line in self.lines[after:])

    def run(self, line, answer=None, seconds=10):
        at = len(self.lines)
        self.p.stdin.write(line + "\n")
        self.p.stdin.flush()
        if answer:
            until(f"`{line}` to say {answer!r}", lambda: self.said(answer, at), seconds)

    def stop(self):
        self.run("stop")
        self.p.wait(60)


def join(s, name, voice=True, **how):
    c = Client(name, s.game, IDS, **how)
    until(f"{name} to join", lambda: c.placed.is_set() or c.closed, 30)
    assert not c.closed, c.closed
    if voice:
        c.request()
        try:
            until(f"{name}'s voice", lambda: c.voice_up)
        except AssertionError as e:
            raise AssertionError(f"{e}; payloads {c.payloads}, closed {c.closed}, secret {c.secret}, proven {getattr(c, 'proven', None)}")
    return c


def hears(speaker, listeners, others=(), **how):
    """Everyone in `listeners` hears what `speaker` says, and no one in `others`."""
    for c in (*listeners, *others, speaker):
        c.sounds.clear()
    speaker.mic(**how)
    for c in listeners:
        until(f"{c.name} to hear {speaker.name}", lambda c=c: c.sounds)
    time.sleep(0.3)
    for c in (*others, speaker):
        assert not c.sounds, f"{c.name} heard {speaker.name}"
    for c in listeners:
        assert len(c.sounds) == 1 and c.sounds[0]["sender"] == speaker.id
    return [c.sounds[0] for c in listeners]


def handshake(s, w):
    w.a, w.b = join(s, "Alice"), join(s, "Bob")
    sec = w.a.secret
    assert (sec["port"], sec["id"], sec["distance"], sec["keep_alive"], sec["mtu"], sec["host"]) == (s.voice, w.a.id, 48.0, 1000, 1275, "")
    until("Alice to see Bob connected", lambda: w.a.states.get(w.b.id, {}).get("disconnected") is False)
    assert w.a.states[w.b.id]["name"] == "Bob"


def proximity_and_whisper(s, w):
    s.run("tp Alice 0 -60 0", "Teleported")
    s.run("tp Bob 20 -60 0", "Teleported")
    w.c = join(s, "Carol")
    s.run("tp Carol 40 -60 0", "Teleported")
    time.sleep(0.3)
    near, far = hears(w.a, [w.b, w.c])
    assert near["kind"] == 2 and near["distance"] == 48.0 and near["flags"] == 0 and near["opus"] == b"opus" * 30
    quiet, = hears(w.a, [w.b], [w.c], whisper=True)
    assert quiet["distance"] == 24.0 and quiet["flags"] == 1
    hears(w.a, [w.b, w.c], opus=b"")
    s.run("tp Carol 100 -60 0", "Teleported")
    time.sleep(0.3)
    hears(w.a, [w.b], [w.c])
    s.run("execute in minecraft:the_nether run tp Carol 20 100 0", "Teleported")
    time.sleep(1)
    hears(w.a, [w.b], [w.c])
    # A change of dimension doesn't end the voice connection.
    hears(w.c, [], [w.a, w.b])
    assert w.c.voice_up and w.c.secrets == 1


def groups(s, w):
    w.a.payload("voicechat:create_group", text("Team") + b"\x01" + text("pw") + b"\x00\x00")
    until("everyone to see the group", lambda: all(len(c.groups) == 1 for c in (w.a, w.b, w.c)))
    g, info = next(iter(w.b.groups.items()))
    assert info == {"name": "Team", "password": True, "persistent": False, "hidden": False, "kind": 0}
    w.c.joined = None
    w.c.payload("voicechat:set_group", g.bytes + b"\x01" + text("no"))
    until("a wrong password to be refused", lambda: w.c.joined == (None, True))
    w.c.payload("voicechat:set_group", g.bytes + b"\x01" + text("pw"))
    until("Carol to be in", lambda: w.c.joined == (g, False) and w.a.states[w.c.id]["group"] == g)
    sound, = hears(w.a, [w.c], [w.b])
    assert sound["kind"] == 3
    w.a.payload("voicechat:leave_group", b"")
    w.c.payload("voicechat:leave_group", b"")
    until("the empty group to go", lambda: not w.b.groups)


def admin(s, w):
    s.run("voicechat mute alice", "Muted Alice")
    time.sleep(0.3)
    w.a.chat.clear()
    hears(w.a, [], [w.b])
    until("Alice to be told", lambda: any(b"muted you" in m for m in w.a.chat))
    s.run("voicechat status", "Muted and online: Alice")
    s.run("voicechat unmute Alice", "Unmuted Alice")
    time.sleep(0.3)
    hears(w.a, [w.b])
    w.b.command("voicechat broadcast on")
    time.sleep(0.5)
    hears(w.b, [w.a], [w.c])
    s.run("op Bob", "Bob")
    time.sleep(0.7)
    w.b.command("voicechat broadcast on")
    until("Bob to be told", lambda: any(b"hears you now" in m for m in w.b.chat))
    assert {x["kind"] for x in hears(w.b, [w.a, w.c])} == {3}
    w.b.command("voicechat broadcast off")
    time.sleep(0.5)
    hears(w.b, [w.a], [w.c])


def service(s, w):
    """Another plugin has everyone hear Alice, who may not broadcast herself."""
    def taunt(ticks, answer):
        at = len(s.lines)
        w.a.command(f"taunt {ticks}")
        until("the service's answer", lambda: s.said(f"taunt {ticks}: {answer}", at))
        time.sleep(0.2)

    hears(w.a, [w.b], [w.c])
    taunt(40, "true")
    assert {x["kind"] for x in hears(w.a, [w.b, w.c])} == {3}
    time.sleep(2)
    hears(w.a, [w.b], [w.c])
    taunt(2000, "true")
    hears(w.a, [w.b, w.c])
    taunt(0, "true")
    hears(w.a, [w.b], [w.c])
    s.run("voicechat mute Alice", "Muted Alice")
    time.sleep(0.6)
    taunt(40, "false")
    hears(w.a, [], [w.b, w.c])
    s.run("voicechat unmute Alice", "Unmuted Alice")
    time.sleep(0.6)


def rules(s, w):
    """Another plugin makes teams and ghosts. Alice and Bob are together, Carol is in the Nether."""
    def rule(c, team, ghost, distance, answer="true"):
        at = len(s.lines)
        c.command(f"rules {team} {str(ghost).lower()} {distance}")
        until("the service's answer", lambda: s.said(f"rules {team} {str(ghost).lower()} {distance}: {answer}", at))
        time.sleep(0.2)

    s.run("tp Bob Alice", "Teleported")
    rule(w.a, 7, False, 0)
    rule(w.b, 7, False, 0)
    rule(w.c, 7, False, 0)
    assert [x["kind"] for x in hears(w.a, [w.b, w.c])] == [2, 3]
    hears(w.a, [w.b], [w.c], whisper=True)
    rule(w.a, 7, True, 0)
    hears(w.a, [], [w.b, w.c])
    hears(w.b, [w.a, w.c])
    rule(w.c, 7, True, 0)
    hears(w.a, [w.c], [w.b])
    s.run("execute in minecraft:overworld run tp Bob 100 -60 0", "Teleported")
    rule(w.a, 0, False, 0)
    s.run("execute in minecraft:overworld run tp Alice 0 -60 0", "Teleported")
    time.sleep(0.3)
    hears(w.a, [], [w.b, w.c])
    rule(w.a, 0, False, 150)
    sound, = hears(w.a, [w.b], [w.c])
    assert sound["kind"] == 2 and sound["distance"] == 150.0
    # Rules set before the voice connection hold once there is one.
    d = join(s, "Fay", voice=False)
    s.run("tp Fay Alice", "Teleported")
    rule(d, 0, True, 0, "false")
    d.request()
    until("Fay's voice", lambda: d.voice_up)
    hears(d, [], [w.a, w.b])
    hears(w.a, [d, w.b])
    # They end when the player leaves.
    d.leave()
    until("Alice to see Fay go", lambda: d.id not in w.a.states)
    d = join(s, "Fay")
    s.run("tp Fay Alice", "Teleported")
    time.sleep(0.3)
    hears(d, [w.a], [w.b])
    d.leave()
    for c in (w.a, w.b, w.c):
        rule(c, 0, False, 0)
    s.run("tp Bob Alice", "Teleported")
    time.sleep(0.3)
    hears(w.a, [w.b], [w.c])


def turned_off(s, w):
    w.b.payload("voicechat:update_state", b"\x01")
    until("Alice to see it", lambda: w.a.states[w.b.id]["disabled"])
    hears(w.a, [], [w.b])
    w.b.payload("voicechat:update_state", b"\x00")
    until("Alice to see it", lambda: not w.a.states[w.b.id]["disabled"])


def hostile_packets(s, w):
    w.b.sounds.clear()
    stranger = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    mic = b"\x01\x01x" + bytes(9)
    stranger.sendto(w.a.seal(mic), ("127.0.0.1", s.voice))  # the right key from another address
    stranger.sendto(w.a.seal(b"\x05" + w.a.id.bytes + w.a.secret["key"]), ("127.0.0.1", s.voice))
    w.a.voice(mic, key=bytes(16))
    w.a.voice(mic, who=uuid.uuid4())
    for junk in (b"", b"\xff", b"\xff" * 60, bytes(4000), w.a.seal(mic)[:-1], w.a.seal(b"\x01\xff\xff\xff\xff\x0f"), w.a.seal(b"\x63")):
        stranger.sendto(junk, ("127.0.0.1", s.voice))
        w.a.udp.send(junk)
    w.a.payload("voicechat:create_group", b"\xff\xff\xff\xff\x0f")
    w.a.payload("voicechat:create_group", text("a\nb") + b"\x00\x00\x00")
    w.a.payload("voicechat:set_group", b"\x01")
    w.a.payload("voicechat:request_secret", b"")
    w.a.payload("voicechat:nonsense", b"x" * 3000)
    time.sleep(0.5)
    assert not w.b.sounds and not w.a.groups
    stranger.settimeout(0.2)
    try:
        assert not stranger.recv(100), "a stranger got an answer"
    except TimeoutError:
        pass
    hears(w.a, [w.b])


def other_versions(s, w):
    d = join(s, "Dave", voice=False, version=21)
    d.request()
    until("Dave to be told", lambda: any(b"2.6" in m for m in d.chat))
    assert d.secret is None
    e = join(s, "Erin", voice=False, modded=False)
    time.sleep(0.7)
    assert e.payloads == ["minecraft:register"] and w.a.states[e.id]["disconnected"]
    d.leave()
    e.leave()
    until("Alice to see them go", lambda: d.id not in w.a.states and e.id not in w.a.states)


def two_players(s, w):
    w.a, w.b = join(s, "Alice"), join(s, "Bob")
    s.run("tp Bob Alice", "Teleported")
    time.sleep(0.3)
    hears(w.a, [w.b])


def lost_connection(s, w):
    before = w.b.secrets
    w.b.pong = False
    until("Bob to get a new key", lambda: w.b.secrets > before, 15)
    w.b.pong = True
    until("Bob to be back", lambda: w.b.voice_up)
    hears(w.a, [w.b])


def hot_restart(s, w):
    """The players stay, but Calcite forgets their channels, so they're told to rejoin."""
    s.run("voicechat mute Alice", "Muted Alice")
    at = len(s.lines)
    s.run("restart")
    until("the new process to listen", lambda: s.said("Voice listens", at), 30)
    until("Alice to be told", lambda: any(b"Rejoin" in m for m in w.a.chat) or w.a.secrets > 1, 30)
    assert not w.a.closed and not w.b.closed
    for c in (w.a, w.b):
        c.leave()
    time.sleep(0.7)
    w.a, w.b = join(s, "Alice"), join(s, "Bob")
    s.run("tp Bob Alice")
    time.sleep(0.5)
    hears(w.a, [], [w.b])
    hears(w.b, [w.a])


def restart_on_a_taken_port(s, w):
    s.run("voicechat mute Alice", "Muted Alice")
    w.a.leave()
    w.b.leave()
    s.stop()
    taken = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    taken.bind(("127.0.0.1", s.voice))
    s.start()
    until("the log to say so", lambda: s.said("Voice can't listen"))
    a = join(s, "Alice", voice=False)
    a.request()
    b = join(s, "Bob", voice=False)
    b.request()
    until("the states", lambda: "voicechat:states" in a.payloads)
    assert a.secret is None
    taken.close()
    until("voice once the port is free", lambda: a.voice_up and b.voice_up, 40)
    # Alice was muted before the restart.
    hears(a, [], [b])
    hears(b, [a])
    a.leave()
    b.leave()


# Each runs on a server of its own, all at once.
SUITES = {
    "play": [handshake, proximity_and_whisper, groups, admin, service, rules, turned_off, hostile_packets, other_versions],
    "hot restart": [two_players, lost_connection, hot_restart],
    "restart": [two_players, restart_on_a_taken_port],
}


def run(binary, folder, number, name):
    # A clean start, but for vanilla's data, which the server downloads once.
    for old in folder.glob("*") if folder.exists() else []:
        if old.name != "cache":
            shutil.rmtree(old) if old.is_dir() else old.unlink()
    s, w = Server(binary, folder, number), types.SimpleNamespace()
    said = []
    f = s.start
    try:
        s.start()
        for f in SUITES[name]:
            began = time.time()
            f(s, w)
            said.append(f"ok    {name}: {f.__name__} ({time.time() - began:.1f} s)")
        bad = [x for x in s.lines if "voicechat" in x.lower() and re.search("panic|fault|ran out|disabled", x)]
        assert not bad, bad
        good = True
    except Exception as e:
        good = False
        said.append(f"FAIL  {name}: {f.__name__}: {type(e).__name__} {e}")
        said += [f"{c.name} closed: {c.closed} voice: {c.voice_up} payloads: {c.payloads[-8:]}" for c in vars(w).values()]
        said += s.lines[-40:]
    finally:
        if s.p.poll() is None:
            s.stop()
    print("\n".join(said), flush=True)
    return good


def main():
    folder = pathlib.Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "build/run"
    with ThreadPoolExecutor() as pool:
        runs = [pool.submit(run, sys.argv[1], folder / name, n, name) for n, name in enumerate(SUITES)]
    sys.exit(not all(r.result() for r in runs))


if __name__ == "__main__":
    main()
