"""Language of the installed session, including launches from older launchers.

The launcher activates the Russian pack before spawning the worker. Missing
packs mean original English. Do not use the Windows locale or another user's
launcher preferences. The presentation captures this once for the whole recap.
"""
from pathlib import Path
import os
from portable_paths import INSTALL


def current_language(install=None):
    selected=os.environ.get('HUNGER_UI_LANGUAGE')
    if selected in ('en','ru'):
        return selected
    paks = Path(install or INSTALL)/'Hunger/Content/Paks'
    for pak in paks.glob('Hunger-Russian*_P.pak'):
        if all(pak.with_suffix(ext).is_file() for ext in ('.pak', '.utoc', '.ucas')):
            return 'ru'
    return 'en'

def failure_message(reason, stopped, run, language):
    if language=='en':
        labels={'NATIVE_ACCESS_VIOLATION':'The game engine encountered an error.',
                'SAVE_WORKER_FAILED':'The local save worker stopped.',
                'SAVE_WORKER_EXITED':'The local save worker exited unexpectedly.',
                'RESTORE_TIMEOUT':'Loading the local save timed out.',
                'TRAVEL_TIMEOUT':'Loading the game map timed out.',
                'NATIVE_BRIDGE_PAUSED':'The local transition stopped because preparation failed.'}
        text=labels.get(reason,'The local game startup could not be verified.')
        text+='\n\n'+('The game was closed to prevent it from remaining stuck.' if stopped else 'The game was not closed automatically. Please close it manually.')
        text+='\nThe last verified save has been retained. Start the game again through the launcher.'
        return 'Hunger: local game stopped',text+'\n\nDiagnostics: '+str(run)
    labels={'NATIVE_ACCESS_VIOLATION':'Произошла ошибка игрового движка.',
            'SAVE_WORKER_FAILED':'Остановился локальный загрузчик сохранения.',
            'SAVE_WORKER_EXITED':'Локальный загрузчик сохранения неожиданно завершился.',
            'RESTORE_TIMEOUT':'Загрузка локального сохранения не завершилась вовремя.',
            'TRAVEL_TIMEOUT':'Загрузка игровой карты не завершилась вовремя.',
            'NATIVE_BRIDGE_PAUSED':'Локальный переход остановлен из-за ошибки подготовки.'}
    text=labels.get(reason,'Не удалось проверить безопасный запуск локальной игры.')
    text+='\n\n'+('Игра закрыта, чтобы не оставаться зависшей.' if stopped else 'Игра не была закрыта автоматически. Закройте её вручную.')
    text+='\nПоследнее проверенное сохранение сохранено. Запустите игру через лаунчер ещё раз.'
    return 'Hunger: локальная игра остановлена',text+'\n\nДиагностика: '+str(run)
