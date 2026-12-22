# Voice chat for Calcite

A plugin that lets players on a [Calcite](https://github.com/ellipog/calcite) server talk with the [Simple Voice Chat](https://modrinth.com/plugin/simple-voice-chat) mod.

This is an unofficial server for the mod's network protocol, written from scratch. It isn't made or endorsed by the authors of Simple Voice Chat, and contains none of their code or assets.

**Experimental.** The mod's 2.6.28 connects to a real Calcite server and plays what another player says, on Fabric and on NeoForge. Its microphone was tried on NeoForge only, and works. The [voice_chat](https://github.com/JKearnsl/voice-chat) mod for Horizon, built for 26.4.1, works both ways too. That was with one player on the mod and a test client as the other; everything else is tested with test clients only. It hasn't seen a busy server yet.

## What works

- Proximity voice: 48 blocks, or 24 for a whisper.
- Groups: normal, open and isolated, with or without a password.
- Players who turned voice chat off, or aren't connected, show as such to others.
- Operators can mute players, also over restarts, and broadcast to the whole server.
- Permissions for speaking, listening, groups, broadcasting and administration.
- Services with which another plugin has everyone hear a player for a while, makes teams and ghosts, or sets how far a player is heard.

## What it needs

| | |
| --- | --- |
| Server | Calcite with plugin API 1.7, on Linux x64. Tested on `nightly-2026-12-22`. |
| Minecraft | Java Edition 26.4.1 |
| Mod | Simple Voice Chat 2.6 for 26.4.1 (compatibility version 20). It was written for 2.6.28. Another version is refused, and the player is told in the chat. |
| Network | One UDP port, 24454 unless you change it |

Players without the mod can join and play as usual.

## Install

1. Put `voicechat.calcite` in the server's `plugins` folder. [Build it](#build) if there's no release.
2. Grant what it asks for, in `plugins/capabilities.toml`:

   ```toml
   [plugins.voicechat]
   grant = ["modded_clients", "udp_listen", "messaging"]
   ```

3. Open UDP port 24454 in the firewall. This is separate from the game's TCP port.
4. Start the server. The log says `Voice listens on UDP 0.0.0.0:24454`.

If the port is taken, the server runs on without voice, the log says so, and the plugin tries again every 30 seconds.

## Settings

The plugin writes `plugins/voicechat/config.toml` when it first loads. A change takes effect when the server restarts.

| Setting | Default | |
| --- | --- | --- |
| `port` | `24454` | The UDP port, from 1024 to 65535 |
| `bind_address` | `"0.0.0.0"` | The local address to listen on. `"::"` for IPv6 |
| `voice_host` | `""` | Where clients send voice, as `host`, `host:port` or `:port`. Empty for the address they joined with. Set it when the game goes through a proxy that voice doesn't |
| `distance` | `48.0` | How many blocks away a voice is heard |
| `whisper_distance` | `24.0` | The same for a whisper |
| `codec` | `"voip"` | What clients tune their audio for: `voip`, `audio` or `lowdelay` |
| `mtu` | `1275` | The largest audio packet in bytes, from 256 |
| `keep_alive_ms` | `1000` | Time between connection checks. A client is gone after ten without an answer |
| `groups` | `true` | Whether players can use groups |
| `allow_recording` | `true` | Whether clients may record what they hear |
| `voice_budget_ms` | `6` | CPU time one tick's voice may take. See [Performance](#performance) |

## Commands

| Command | |
| --- | --- |
| `/voicechat mute <player>` | Nobody hears the player until you unmute them. They're told when they speak. |
| `/voicechat unmute <player>` | Works for players who are offline too. |
| `/voicechat broadcast <on\|off>` | Everyone on the server hears you, in every dimension. |
| `/voicechat status` | The port, how many players are connected, and who's muted. |

The protocol has no field for a mute by an operator, so other players' clients don't show it.

## Permissions

| Permission | Default |
| --- | --- |
| `voicechat.speak` | Everyone |
| `voicechat.listen` | Everyone |
| `voicechat.groups` | Everyone |
| `voicechat.broadcast` | Operators, level 2 |
| `voicechat.admin` | Operators, level 2. For `mute`, `unmute` and `status` |

## For other plugins

The plugin exports two services. Copy the declaration of the one you want, and call it from a region. `lookup` fails with `not_found` when this plugin isn't there, so you needn't depend on it. Your plugin needs the `messaging` capability.

[tests/taunt](tests/taunt/taunt.calx) is a whole plugin that uses both.

### Broadcasts

`voicechat.broadcast`, version 1.0.0, has everyone on the server hear a player, in every dimension, for a number of ticks. The player doesn't need the permission of the same name.

```calx
@service_fn(service: "voicechat.broadcast", version: "1.0.0", index: 0, answer: "bool")
pub struct Start {
    // The halves of the player's UUID, as `player_uuid` gives them.
    pub most: u64
    pub least: u64
    pub ticks: i32
}

fn taunt(ctx: RegionCtx, player: Player) ! AbiError {
    let id = try ctx.player_uuid(player)
    let voice = try Start.lookup(ctx, String("voicechat"))
    let heard = try Start { most: id.most, least: id.least, ticks: 100 }.call(ctx, voice)
}
```

- It answers `false`, and does nothing, for a player nobody can hear: one who isn't connected, turned voice chat off, is muted, or doesn't have `voicechat.speak`.
- A new call replaces the time that was left. 0 ticks ends it.
- It starts a tick after the call, and ends when the player leaves.

### Rules for a player

`voicechat.rules`, version 1.0.0, says who hears a player, and from how far:

```calx
@service_fn(service: "voicechat.rules", version: "1.0.0", index: 0, answer: "bool")
pub struct Rules {
    pub most: u64
    pub least: u64
    pub team: i32
    pub ghost: bool
    pub distance: i32
}
```

- **`team`**: players with the same number hear each other anywhere, in another dimension too, and whatever voice chat groups they're in. One who's near hears the player from where they stand, one who's farther away without a direction. A whisper only reaches who's near. Others hear the player as usual. 0 is no team.
- **`ghost`**: only other ghosts hear the player. This goes before teams, groups and broadcasts. A ghost hears everyone as usual.
- **`distance`**: how many blocks away the player is heard, up to 1024. A whisper scales along, by `whisper_distance / distance` in the settings. 0 is the `distance` setting.
- A new call replaces all three. `0, false, 0` clears them. They start a tick after the call and end when the player leaves.
- It answers whether the player's voice is connected. If not, the rules are kept for when it is.
- Mutes and permissions still hold.
- Calling it again with the same values is cheap, as nothing is stored then.

## Limits

- **Voice comes in steps of 50 ms.** Calcite hands plugins their datagrams once a tick. On a server that can't keep up 20 ticks a second, voice stutters.
- **About 100 people can talk at once**, as Calcite passes on 256 datagrams a tick and each speaker sends 50 a second. What the processor can take may be less.
- **After Calcite's hot restart (`/restart`), players have to rejoin** to get voice back. Calcite keeps them connected but forgets which mod channels their client has. The plugin tells them in the chat. An ordinary restart is fine.
- Spectators speak and are heard like other players, unless another plugin makes them [ghosts](#rules-for-a-player).
- Mod versions with another compatibility version, such as 21, don't work.

## Performance

Every listener gets a packet of their own, encrypted with AES, so what counts is speakers times listeners. This is the median CPU time of one tick's voice, which should stay under the plugin's budget of 10 ms:

| | Ryzen 9 7950X, AES in hardware | A desktop PC without it |
| --- | --- | --- |
| 20 speakers with 10 listeners each, 2 packets a speaker | 0.3 ms | 7.0 ms |
| The same with 3 packets a speaker | 0.4 ms | 10.5 ms |
| One broadcast to 100 players | 0.4 ms | 5.3 ms |
| 85 speakers with 10 listeners each | 1.8 ms | 45 ms |
| 50 speakers in one crowd | 4.4 ms | 118 ms |

So run it on a processor with AES. On a virtual machine, `grep -c aes /proc/cpuinfo` says whether the guest sees it. If it says 0, the hypervisor or the firmware hides it.

When a tick's voice takes more than `voice_budget_ms`, the rest of that tick's packets is dropped and the log says so. To allow more, raise it together with the plugin's budget, and keep it a few milliseconds under that:

```toml
[plugins.voicechat]
grant = ["modded_clients", "udp_listen", "messaging"]
tick-budget-ms = 20
```

That time comes out of the server's 50 ms a tick.

## Security

Voice is encrypted with AES-128-GCM between each client and the server, with a new random key per connection that's sent over the game connection. The server can hear everything. A packet counts only if its UUID, key and sender's address belong together, and what doesn't read is ignored without an answer. Clients are limited to 150 voice packets a second.

## Build

You need the Calx compiler, `git`, and a `calcite` binary, which does the packing.

```sh
scripts/setup.sh                                 # fetches the Calcite SDK at a pinned commit
CALCITE=/path/to/calcite tools/package.sh        # writes dist/voicechat.calcite
```

## Test

```sh
calx test tests/protocol.calx
calx test tests/voice.calx
CALCITE=/path/to/calcite tools/package.sh --tests
python3 tests/server.py /path/to/calcite         # needs Python's cryptography package
```

The last one starts three real servers and plays on them with test clients. It writes an `eula.txt` that says you agree to [Minecraft's EULA](https://aka.ms/MinecraftEULA). `tests/load.calx` measures the numbers above.

## Licence

[MIT](LICENSE). Simple Voice Chat has its own licence, and players get it from its authors.
