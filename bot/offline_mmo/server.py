"""/mmo commands that control the OfflineMMO game server on this Windows host."""
import asyncio
import json
import logging
import os
import re
import time
from pathlib import Path

import discord
from discord import app_commands

from ..servers.control import fit, report, run_process, tail
from ..servers.profile import ServerError

log = logging.getLogger('compabot.mmo')

DEFAULT_DIR = r'C:\OfflineMMO_Server'
DEFAULT_BACKUPS = r'C:\OfflineMMO_Backups\characters'
DOWNLOAD = 'https://github.com/Alorbieski91/OfflineMMO-Builds/releases/latest'
SCRIPT = Path(__file__).resolve().parent / 'Manage-OfflineMMO.ps1'
# The server needs a few seconds to load its map.
READY_TIMEOUT = 2 * 60
READY_POLL = 3
ACCEPTED = re.compile(r'NotifyAcceptingConnection accepted from: (\S+)')
CLOSED = re.compile(r'UNetConnection::Close: \[UNetConnection\] RemoteAddr: ([^,\s]+)')


def count_players(log_text):
    """How many connections the server log says are open right now."""
    connected = set()
    for line in log_text.splitlines():
        if match := ACCEPTED.search(line):
            connected.add(match[1])
        elif match := CLOSED.search(line):
            connected.discard(match[1])
    return len(connected)


def online(count):
    return f'{count} {"player is" if count == 1 else "players are"} online'


class MMOServer:
    def __init__(self, admins, root=DEFAULT_DIR, backups=DEFAULT_BACKUPS, run=run_process):
        self.admins = frozenset(admins)
        self.root = Path(root)
        self.backups = Path(backups)
        self.run = run
        self.windows = os.name == 'nt'
        self.lock = asyncio.Lock()

    @property
    def installed(self):
        return self.windows and (self.root / 'Start-Server.bat').is_file()

    async def script(self, action):
        return await self.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                               '-File', str(SCRIPT), '-Action', action],
                              {'OFFLINEMMO_ROOT': str(self.root), 'OFFLINEMMO_BACKUPS': str(self.backups)})

    async def do(self, action):
        """Run one action that changes something, or raise ServerError. Returns its report."""
        code, output = await self.script(action)
        log.info('%s exited with %s:\n%s', action, code, output)
        if code != 0:
            raise ServerError(report(action, code, output))
        return tail(output)

    def claim(self):
        """The lock that lets one action run at a time; refuses instead of waiting in line."""
        if self.lock.locked():
            raise ServerError('Another /mmo action is still running. Try again when it finishes.')
        return self.lock

    async def status(self):
        code, output = await self.script('Status')
        lines = [line.strip() for line in output.splitlines() if line.strip().startswith('{')]
        try:
            if code != 0:
                raise ValueError
            state = json.loads(lines[-1])
        except (IndexError, ValueError):
            raise ServerError(f'Status check failed:\n{tail(output)}') from None
        if state['running']:
            text = self.current_log(state['started'])
            state['players'] = None if text is None else count_players(text)  # None: can't tell
        backups = list(self.backups.glob('Characters-*.zip'))
        state['backup'] = int(max(p.stat().st_mtime for p in backups)) if backups else None
        return state

    def current_log(self, started):
        """The server log text, or None if it is missing or left over from an earlier run."""
        path = self.root / 'OfflineMMO' / 'Saved' / 'Logs' / 'OfflineMMO.log'
        try:
            return None if path.stat().st_mtime < started else path.read_bytes().decode('utf-8', 'replace')
        except OSError:
            return None

    async def refuse_if_playing(self, what):
        state = await self.status()
        if state['running'] and state['players'] is None:
            raise ServerError(f"I can't tell whether anyone is playing, so I did not {what} the OfflineMMO server.")
        if state['running'] and state['players']:
            raise ServerError(f'{online(state["players"])}, so I did not {what} the OfflineMMO server.')

    async def wait_ready(self):
        deadline = time.monotonic() + READY_TIMEOUT
        while True:
            await asyncio.sleep(READY_POLL)
            state = await self.status()
            if state['running'] and state['ready']:
                return 'It is ready for players.'
            if time.monotonic() >= deadline:
                return 'It is not ready for players yet. Check `/mmo status` in a minute.'

    async def start(self):
        async with self.claim():
            return f'{await self.do("Start")}\n{await self.wait_ready()}'

    async def stop(self, force=False):
        async with self.claim():
            if not force:
                await self.refuse_if_playing('stop')
            return await self.do('Stop')

    async def restart(self):
        async with self.claim():
            await self.refuse_if_playing('restart')
            return f'{await self.do("Stop")}\n{await self.do("Start")}\n{await self.wait_ready()}'

    async def backup(self):
        async with self.claim():
            return await self.do('Backup')


def describe(state):
    if not state['running']:
        lines = ['**OfflineMMO** is offline.' + (' It is being started again.' if state['loop'] else '')]
    else:
        ready = 'ready for players' if state['ready'] else 'still loading'
        lines = [f"**OfflineMMO** is online since <t:{state['started']}:R> ({ready}).", f"{online(state['players'])}." if state['players'] is not None else "I can't tell how many are playing."]
    if state['backup']:
        lines.append(f"Last character backup: <t:{state['backup']}:R>.")
    lines.append(f'Newest version of the game: <{DOWNLOAD}>')
    return '\n'.join(lines)


def install_mmo_commands(bot, server):
    group = app_commands.Group(name='mmo', description='The OfflineMMO game server.', guild_only=True)

    async def reply(interaction, action, admins_only=True):
        if admins_only and interaction.user.id not in server.admins:
            await interaction.response.send_message('Only the server admins can do that, compa.', ephemeral=True)
            return
        await interaction.response.defer(thinking=True)
        try:
            text = await action()
        except ServerError as error:
            text = str(error)
        await interaction.followup.send(fit(text))

    @group.command(name='status', description='Is the OfflineMMO server on, and how many are playing? Also where to get the game.')
    async def status(interaction: discord.Interaction):
        async def action():
            return describe(await server.status())
        await reply(interaction, action, admins_only=False)

    @group.command(name='start', description='Start the OfflineMMO server.')
    async def start(interaction: discord.Interaction):
        await reply(interaction, server.start)

    @group.command(name='stop', description='Close the OfflineMMO server and back up the characters.')
    @app_commands.describe(force='Stop it even if players are online.')
    async def stop(interaction: discord.Interaction, force: bool = False):
        await reply(interaction, lambda: server.stop(force))

    @group.command(name='restart', description='Restart the OfflineMMO server (only when nobody is on).')
    async def restart(interaction: discord.Interaction):
        await reply(interaction, server.restart)

    @group.command(name='backup', description='Back up the OfflineMMO characters now.')
    async def backup(interaction: discord.Interaction):
        await reply(interaction, server.backup)

    bot.tree.add_command(group)
