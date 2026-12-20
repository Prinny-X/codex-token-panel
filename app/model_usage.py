"""One counter for historical and live Codex usage. Only inspect structured events."""
from dataclasses import dataclass, field
from hashlib import blake2s

ROUTES = ('model_reroute', 'model_rerouted', 'model/rerouted')
WANTED = tuple(f'"{k}"'.encode() for k in (
    'task_started', 'task_complete', 'turn_aborted', 'turn_context',
    'token_usage_record', 'token_count', *ROUTES))
KEYS = ('input_tokens', 'cached_input_tokens', 'output_tokens', 'reasoning_output_tokens')


def counts(d):
    return [max(0, int(d.get(k) or 0)) for k in KEYS]


def model_name(value):
    if isinstance(value, str) and 0 < len(value.strip()) <= 160:
        return value.strip()
    return None


@dataclass
class Meter:
    configured: str | None
    routed: str | None = None
    turn_id: str | None = None
    total: list | None = None
    mirror: list | None = None
    recent: list = field(default_factory=list)
    source: str = 'setting'
    model: str | None = None

    def consume(self, kind, data):
        turn = data.get('turn_id') or data.get('turnId')
        if kind in ('task_started', 'turn_context'):
            if kind == 'task_started' or not turn or turn != self.turn_id:
                self.routed = self.mirror = None
                self.source = 'setting'
                self.turn_id = turn
            if kind == 'turn_context':
                self.configured = model_name(data.get('model')) or self.configured
            self.model = self.routed or self.configured
            return
        if kind in ROUTES:
            if turn and self.turn_id and turn != self.turn_id:
                return
            target = model_name(data.get('to_model') or data.get('toModel'))
            if target:
                self.routed = self.model = target
                self.source = 'route'
            return
        if kind == 'token_usage_record':
            # This per-response event precedes a cumulative token_count notification.
            # Commit immediately, even when a refresh splits the pair across reads.
            usage = data.get('usage')
            if not isinstance(usage, dict):
                return
            delta = counts(usage)
            if not (delta[0] or delta[2]):
                return
            cumulative = data.get('thread_token_usage')
            current = counts(cumulative) if cumulative else None
            rid = data.get('response_id')
            if rid:
                key = blake2s(str(rid).encode(), digest_size=12).hexdigest()
                if key in self.recent:
                    return
                self.recent = self.recent[-31:] + [key]
            elif current and current == self.total:
                return
            self.mirror = delta
            self.total = current or [a + b for a, b in zip(self.total or [0]*4, delta)]
            info = data
        elif kind == 'token_count':
            info = data.get('info') or {}
            if not info.get('total_token_usage'):
                return
            current = counts(info['total_token_usage'])
            previous, self.total = self.total, current
            last = info.get('last_token_usage')
            mirror, self.mirror = self.mirror, None
            if current == previous or (mirror and (not last or counts(last) == mirror)):
                return
            if previous and all(current[i] >= previous[i] for i in (0, 2)):
                delta = [max(0, a-b) for a,b in zip(current, previous)]
            else:
                delta = counts(last) if last else current.copy()
        else:
            return
        if not (delta[0] or delta[2]):
            return
        reported = model_name(info.get('model')) or model_name(data.get('model'))
        if self.routed and reported in (None, self.configured, self.routed):
            self.model, self.source = self.routed, 'route'
        elif reported:
            self.model, self.source = reported, 'record'
        else:
            self.model, self.source = self.configured or '未知模型', 'setting'
        delta[1] = min(delta[0], delta[1])
        delta[3] = min(delta[2], delta[3])
        return delta
