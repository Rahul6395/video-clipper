"""
A tiny helper for building an ffmpeg -filter_complex string.

    g = Graph()
    bg = g.add("0:v", "scale=1080:1920")          # -> returns a new label like "s1"
    g.add([bg, "1:v"], "overlay=0:0", out="base")  # explicit label
    g.render()  ->  "[0:v]scale=1080:1920[s1];[s1][1:v]overlay=0:0[base]"

Each step only has to know its input label(s) and gives back its output label.
"""

from __future__ import annotations

from typing import Optional, Sequence, Union


class Graph:
    def __init__(self) -> None:
        self._chains: list[str] = []
        self._n = 0

    def label(self, prefix: str = "s") -> str:
        """A new unique label name."""
        self._n += 1
        return f"{prefix}{self._n}"

    def add(self, inputs: Union[str, Sequence[str]], filters: str,
            out: Optional[Union[str, Sequence[str]]] = None) -> Union[str, list[str]]:
        """
        Add one chain: [inputs]filters[outputs].
        out=None -> one new auto label; out="name" -> that label; out=[...] -> several outputs.
        Returns the output label (or list of labels).
        """
        ins = [inputs] if isinstance(inputs, str) else list(inputs)
        if out is None:
            outs = [self.label()]
        elif isinstance(out, str):
            outs = [out]
        else:
            outs = list(out)
        self._chains.append("".join(f"[{i}]" for i in ins) + filters + "".join(f"[{o}]" for o in outs))
        return outs[0] if isinstance(out, (str, type(None))) else outs

    def render(self) -> str:
        return ";".join(self._chains)

    def __len__(self) -> int:
        return len(self._chains)
