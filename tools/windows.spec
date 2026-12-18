from PyInstaller.utils.hooks import collect_submodules

from tools.build_app import APP_NAME, ICON, ROOT, omit_tk_gallery_images
from tools.release_gate import FORBIDDEN_MODULES, FROZEN_MODULES, UI_ART


analysis = Analysis(
    [str(ROOT / "wwguide" / "__main__.py")],
    pathex=[str(ROOT)],
    datas=[(str(ROOT / "assets" / name), "art") for name in UI_ART] + [
        (str(ROOT / "wwguide" / "practice_card.html"), "wwguide")],
    hiddenimports=[*FROZEN_MODULES, *collect_submodules("mss")],
    excludes=sorted(FORBIDDEN_MODULES),
)
pyz = PYZ(analysis.pure)
# Redirected output from offline commands can contain symbols outside Windows' active code page.
options = [("X utf8", None, "OPTION")]
exe = EXE(pyz, analysis.scripts, options, exclude_binaries=True, name=APP_NAME,
          console=False, icon=str(ICON))
COLLECT(exe, analysis.binaries, omit_tk_gallery_images(analysis.datas), name=APP_NAME)
