from functools import partial

from app.bihuo_suite.kaipai.runtime import compile_request as compile_style
from app.bihuo_suite.kaipai.runtime import render_mp4 as render_mp4

compile_request = partial(compile_style, 5)
