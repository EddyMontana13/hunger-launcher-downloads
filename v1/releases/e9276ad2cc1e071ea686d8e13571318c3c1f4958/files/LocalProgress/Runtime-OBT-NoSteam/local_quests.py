"""New players have no accepted quests before their first native NPC conversation.

Existing character saves are restored unchanged by profile_worker. This module
only supplies and verifies the brand-new-character branch.
"""
from local_quest_dialogue import commands as dialogue_commands


def initial_seed():
    # Starting Q01 as Active here suppresses its introductory conversation.
    # Quest acceptance must be driven by the player's actual NPC interaction.
    return []


def validate_initial_readback(payload):
    if payload['quests'] or payload['questLines']:
        raise ValueError('A new character acquired quest progress before the first NPC conversation')
    return True


if __name__=='__main__':
    assert initial_seed()==[]
    assert validate_initial_readback({'quests':[], 'questLines':[]})
    print('PASS: new player has no pre-accepted quests; native NPC acceptance still requires a live test')
