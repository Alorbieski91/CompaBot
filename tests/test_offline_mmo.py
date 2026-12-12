import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from Compabot import create_bot
from bot.offline_mmo import server as mmo

ADMIN = 2
# Trimmed from a real OfflineMMO.log
JOIN = ('[1]LogNet: NotifyAcceptingConnection accepted from: 100.64.0.9:62161\n'
        '[1]LogNet: NotifyAcceptedConnection: Name: Forest_Main, [UNetConnection] RemoteAddr: 100.64.0.9:62161, Name: IpConnection_1\n'
        '[1]LogNet: Join succeeded: Player 1\n')
LEAVE = '[2]LogNet: UNetConnection::Close: [UNetConnection] RemoteAddr: 100.64.0.9:62161, Name: IpConnection_1, Driver: x\n'


class FakeHost:
    """Stands in for Manage-OfflineMMO.ps1."""
    def __init__(self, running=True):
        self.running, self.actions, self.fail = running, [], None

    async def __call__(self, argv, env=None):
        action = argv[-1]
        if action == 'Status':
            state = {'running': self.running, 'loop': self.running}
            if self.running:
                state |= {'started': int(time.time()) - 60, 'ready': True}
            return 0, '#< CLIXML\n' + json.dumps(state) + '\n'
        self.actions.append(action)
        if action == self.fail:
            return 1, 'It broke.'
        if action in ('Start', 'Stop'):
            self.running = action == 'Start'
        return 0, f'{action} done.'


@patch.object(mmo, 'READY_POLL', 0)
class MMOCommandTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.log = self.root / 'OfflineMMO' / 'Saved' / 'Logs' / 'OfflineMMO.log'
        self.log.parent.mkdir(parents=True)
        self.bot = create_bot(server_admins=[ADMIN], mmo_dir=self.root)
        self.host = self.bot.mmo.run = FakeHost()
        self.bot.mmo.backups = self.root / 'backups'
        mmo.install_mmo_commands(self.bot, self.bot.mmo)

    async def asyncTearDown(self):
        await self.bot.close()
        self.folder.cleanup()

    async def use(self, name, user=ADMIN, **options):
        interaction = SimpleNamespace(user=SimpleNamespace(id=user),
                                      response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
                                      followup=SimpleNamespace(send=AsyncMock()))
        await self.bot.tree.get_command('mmo').get_command(name).callback(interaction, **options)
        sent = interaction.followup.send.call_args or interaction.response.send_message.call_args
        return sent.args[0]

    async def test_registration(self):
        group = self.bot.tree.get_command('mmo')
        self.assertEqual({c.name for c in group.commands}, {'status', 'start', 'stop', 'restart', 'backup'})
        group.to_dict(self.bot.tree)

    async def test_only_admins_can_change_anything(self):
        for name in ('start', 'stop', 'restart', 'backup'):
            self.assertIn('Only the server admins', await self.use(name, user=99))
        self.assertEqual(self.host.actions, [])

    async def test_everyone_can_see_the_status(self):
        self.log.write_text(JOIN)
        text = await self.use('status', user=99)
        self.assertIn('is online since', text)
        self.assertIn('1 player is online', text)
        self.assertIn(mmo.DOWNLOAD, text)
        self.assertNotIn('100.64', text)

    async def test_status_offline(self):
        self.host.running = False
        self.assertIn('is offline', await self.use('status'))

    async def test_stop_and_restart_are_refused_while_someone_plays(self):
        self.log.write_text(JOIN)
        for name in ('stop', 'restart'):
            self.assertIn('1 player is online, so I did not', await self.use(name))
        self.assertEqual(self.host.actions, [])
        await self.use('stop', force=True)
        self.assertEqual(self.host.actions, ['Stop'])

    async def test_restart_after_everyone_left(self):
        self.log.write_text(JOIN + LEAVE)
        self.assertIn('ready for players', await self.use('restart'))
        self.assertEqual(self.host.actions, ['Stop', 'Start'])

    async def test_a_failed_stop_does_not_start(self):
        self.log.write_text(JOIN + LEAVE)
        self.host.fail = 'Stop'
        self.assertIn('Stop failed', await self.use('restart'))
        self.assertEqual(self.host.actions, ['Stop'])

    async def test_one_action_at_a_time(self):
        async with self.bot.mmo.lock:
            self.assertIn('still running', await self.use('backup'))
        self.assertEqual(self.host.actions, [])

    async def test_an_old_log_does_not_count(self):
        self.log.write_text(JOIN)
        os.utime(self.log, (1, 1))
        self.assertIsNone((await self.bot.mmo.status())['players'])
        self.assertIn("can't tell", await self.use('status'))
        for name in ('stop', 'restart'):
            self.assertIn("can't tell", await self.use(name))
        self.assertEqual(self.host.actions, [])

    async def test_commands_only_exist_where_the_server_is(self):
        self.bot.mmo.windows = True
        self.assertFalse(self.bot.mmo.installed)
        (self.root / 'Start-Server.bat').write_text('')
        self.assertTrue(self.bot.mmo.installed)


if __name__ == '__main__':
    unittest.main()
