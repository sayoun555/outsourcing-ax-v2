"""사람이 고치는 YAML 파일(사실 그래프 · 온톨로지)을 읽는 규칙(ADR-031 · ADR-038).

PyYAML의 SafeLoader로 읽되, 한 묶음에 같은 키가 두 번 나오면 거부한다. SafeLoader는 뒤의 값으로
조용히 덮어써서, 같은 키를 두 번 적으면 어느 값이 남았는지 파일만 봐서는 알 수 없다.
"""

from typing import Any

import yaml
from yaml.constructor import ConstructorError


class UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader와 같되, 한 묶음에 같은 키가 두 번 나오면 거부한다."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        keys = [key.value for key, _ in node.value if isinstance(key, yaml.ScalarNode)]
        repeated_keys = sorted({key for key in keys if keys.count(key) > 1})
        if repeated_keys:
            raise ConstructorError(
                None, None, f"같은 키가 두 번 나온다: {', '.join(repeated_keys)}", node.start_mark
            )
        return super().construct_mapping(node, deep=deep)


def load_strict_yaml(yaml_text: str) -> object:
    """글을 YAML로 읽는다. 문법 오류와 겹친 키는 yaml.YAMLError로 알린다."""
    return yaml.load(yaml_text, Loader=UniqueKeyLoader)
