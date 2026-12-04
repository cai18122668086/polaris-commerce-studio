"""把内页从 lucide-react 引入的常用线性图标改成从 components/aurora/filled-icons 引入（同名同参数的面性图标）。
加载圈等没有对应形状的图标留在 lucide-react。视频空间（自带暗色主题）和后台不动。
用法：python3 -I scripts/aurora-icons.py .   重复运行无副作用。"""
import os, re, sys
ROOT = sys.argv[1]
shim = open(os.path.join(ROOT, 'components/aurora/filled-icons.tsx'), encoding='utf-8').read()
MAPPED = set(re.findall(r'^export const (\w+) = make\(', shim, re.M))
# 测试里用 require 直接转译加载的组件解析不了 @/ 别名，保持 lucide-react。
SKIP = ('components/domestic-detail-approval', 'components/domestic-detail-automatic-delivery', 'components/domestic-detail-campaign-review',
        'components/domestic-detail-final-review', 'components/domestic-detail-intake-question',
        'components/video-studio/', 'features/video-studio/', 'app/video', 'components/admin/', 'features/admin/', 'app/admin', 'components/aurora/filled-icons')
IMPORT = re.compile(r'import\s*\{([^}]*)\}\s*from\s*"lucide-react";?')
changed = 0
for base in ('app', 'components', 'features'):
    for dirpath, _, files in os.walk(os.path.join(ROOT, base)):
        for name in files:
            if not name.endswith('.tsx'):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, ROOT).replace(os.sep, '/')
            if rel.startswith(SKIP):
                continue
            src = open(path, encoding='utf-8').read()
            m = IMPORT.search(src)
            if not m:
                continue
            specs = [s.strip() for s in m.group(1).split(',') if s.strip()]
            keep, move = [], []
            for spec in specs:
                ident = spec.split(' as ')[0].strip()
                (move if ident in MAPPED and not spec.startswith('type ') else keep).append(spec)
            if not move:
                continue
            new = ''
            if keep:
                new += 'import { ' + ', '.join(keep) + ' } from "lucide-react";\n'
            new += 'import { ' + ', '.join(move) + ' } from "@/components/aurora/filled-icons";'
            src = src[:m.start()] + new + src[m.end():]
            open(path, 'w', encoding='utf-8').write(src)
            changed += 1
print('files changed:', changed)
