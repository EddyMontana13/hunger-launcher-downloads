"""Validate all shipped Python dependencies, including imports inside functions."""
import ast
import sys
from pathlib import Path

def validate(root):
    root=Path(root);modules={p.stem for p in root.glob('*.py')};missing=[]
    for path in root.glob('*.py'):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8-sig'),filename=str(path))):
            names=[]
            if isinstance(node,ast.Import):names=[a.name.split('.')[0] for a in node.names]
            elif isinstance(node,ast.ImportFrom) and node.module and not node.level:names=[node.module.split('.')[0]]
            elif isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and node.func.id=='__import__' and node.args and isinstance(node.args[0],ast.Constant) and isinstance(node.args[0].value,str):names=[node.args[0].value.split('.')[0]]
            for name in names:
                if name not in modules and name not in sys.stdlib_module_names:missing.append(path.name+': '+name)
    for name in ('prestige_runtime.txt','mastery_reset_runtime.txt'):
        if not (root/name).is_file():missing.append(name)
    for name in ('JsProvider.dll','ChakraCore.dll'):
        if not (root.parent.parent/'Tools/Debuggers/x64'/name).is_file():missing.append(name)
    if missing:raise ValueError('Missing offline dependencies: '+', '.join(sorted(set(missing))))
    return sorted(modules)

if __name__=='__main__':
    names=validate(Path(__file__).resolve().parent)
    print('OFFLINE_DEPENDENCIES_OK:',len(names),'modules; native script assets and providers present')
