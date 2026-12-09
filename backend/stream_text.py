class StopTokenFilter:
    _TOKENS = (
        "<|endoftext|>", "<|end_of_text|>", "<|fim_suffix|>", "<|im_end|>",
        "<|eot_id|>", "<|end_of_turn|>", "<end_of_turn>", "<eos>", "</s>",
    )
    _MAX_TRAILING = 32

    def __init__(self, *, stop_tokens=None):
        self._pending = ""
        configured = []
        if isinstance(stop_tokens, (list, tuple)):
            for token in stop_tokens:
                if isinstance(token, str) and token and len(token) <= 4096:
                    if token not in configured:
                        configured.append(token)
                if len(configured) >= 32:
                    break
        self._tokens = tuple(configured) if configured else self._TOKENS

    def feed(self, text: str) -> str:
        self._pending += text
        matches = [
            (self._pending.find(token), token)
            for token in self._tokens
            if self._pending.find(token) >= 0
        ]
        if matches:
            start, token = min(matches, key=lambda match: match[0])
            after = self._pending[start + len(token):]
            if len(after) > self._MAX_TRAILING and after.strip():
                output, self._pending = self._pending, ""
                return output
            output, self._pending = self._pending[:start], self._pending[start:]
            return output
        hold = 0
        for token in self._tokens:
            limit = min(len(token) - 1, len(self._pending))
            for size in range(limit, 0, -1):
                if self._pending.endswith(token[:size]):
                    hold = max(hold, size)
                    break
        if not hold:
            output, self._pending = self._pending, ""
            return output
        output, self._pending = self._pending[:-hold], self._pending[-hold:]
        return output

    def finish(self) -> str:
        pending, self._pending = self._pending, ""
        while True:
            trimmed = pending.rstrip()
            token = next((item for item in self._tokens if trimmed.endswith(item)), None)
            if token is None:
                break
            pending = trimmed[:-len(token)] + pending[len(trimmed):]
        return pending
