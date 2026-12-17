"""只读检查工作台可用的头像模板。"""

from dataclasses import dataclass
from pathlib import Path

from wwguide.vision.identify import _portrait_vector, load_templates


@dataclass(frozen=True)
class TemplateCoverage:
    covered: int
    total: int


def _portrait_family(char_id: str) -> str:
    # 漂泊者的各形态共用头像，由战斗 HUD 的元素图标区分。
    return "rover" if char_id.startswith("rover-") else char_id


def check_template_coverage(folder: Path, roster_ids: frozenset[str]) -> TemplateCoverage:
    expected = {_portrait_family(char_id) for char_id in roster_ids}
    covered = set()
    for char_id, image in load_templates(folder):
        if char_id not in roster_ids:
            continue
        family = _portrait_family(char_id)
        if family not in covered and _portrait_vector(image) is not None:
            covered.add(family)
    return TemplateCoverage(len(covered), len(expected))
