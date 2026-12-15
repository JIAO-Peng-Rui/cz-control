from collections import deque

from cz_control.devices.translation.transport import _LineTransport


class Lines(_LineTransport):
    def __init__(self, lines):
        super().__init__(timeout_seconds=1)
        self.lines = deque(lines)
        self.writes = []

    def _connect(self):
        pass

    def _write(self, data):
        self.writes.append(data)

    def _readline(self):
        return self.lines.popleft()


def test_error_prompt_and_echo_do_not_poison_limit_assignment_readback():
    transport = Lines(['?', '? PR IS,2', '? IS = 2, 3, 1'])
    assert transport.transact((), 'PR IS,2') == 'IS = 2, 3, 1'
    assert transport.writes == [b'PR IS,2\r']


def test_error_prompt_preserves_negative_velocity_and_error_value():
    transport = Lines(['? PR V', '? -123', '? PR ER', '? 83'])
    assert transport.transact((), 'PR V') == '-123'
    assert transport.transact((), 'PR ER') == '83'
