"""只读检查工作台可用的头像模板。"""

from dataclasses import dataclass
from pathlib import Path

import cv2

from wwguide.vision.identify import _portrait_vector
from wwguide.vision.image_io import read_image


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
    # 与 load_templates 一样，头像的在场和离场版本归到同一 ID。
    for path in folder.glob("char_*.png"):
        char_id = path.stem.removeprefix("char_").removesuffix("_off")
        if char_id not in roster_ids:
            continue
        family = _portrait_family(char_id)
        if family in covered:
            continue
        try:
            image = read_image(path)
            if image is not None and _portrait_vector(image) is not None:
                covered.add(family)
        except cv2.error:
            # OpenCV 对空文件等输入可能抛异常，继续检查其余头像。
            continue
    return TemplateCoverage(len(covered), len(expected))
