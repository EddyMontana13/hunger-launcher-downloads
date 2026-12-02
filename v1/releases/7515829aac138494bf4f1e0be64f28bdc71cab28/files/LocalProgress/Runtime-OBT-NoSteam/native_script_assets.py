"""Materialize shipped debugger scripts in this run, preserving their module names."""
from pathlib import Path

def materialize(run,name):
    if name not in ('prestige_runtime','mastery_reset_runtime'):raise ValueError('Unknown native script')
    source=Path(__file__).with_name(name+'.txt')
    data=source.read_bytes()
    directory=Path(run)/'native-scripts';directory.mkdir(parents=True,exist_ok=True)
    destination=directory/(name+'.js')
    if not destination.is_file() or destination.read_bytes()!=data:
        temporary=destination.with_suffix('.tmp');temporary.write_bytes(data);temporary.replace(destination)
    return destination
