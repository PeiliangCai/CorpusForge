"""Screen augmented slices and publish traceable image–text datasets."""

from pathlib import Path
import sys


# T3 is a sibling repository module with a source-tree entry point.
_T3_CODE = str(Path(__file__).resolve().parents[3] / "RegionAugmentationEngine/code")
if _T3_CODE not in sys.path:
    sys.path.append(_T3_CODE)
