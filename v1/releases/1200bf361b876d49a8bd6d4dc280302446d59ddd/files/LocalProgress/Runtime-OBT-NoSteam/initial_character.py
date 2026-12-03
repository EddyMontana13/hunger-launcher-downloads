"""Fresh character state from native spawn, without borrowing another save."""
from local_profile import capture
from local_quests import initial_seed
from local_characters import verify_identity
from local_profile import roots


def create(r):
    selected = verify_identity(r, roots(r, require_ready=False))
    payload = capture(r, initializing=True)
    payload['selectedCharacter'] = dict(selected, level=1, prestige=0)
    experience = payload['components']['experience']['ExperienceState']
    # CDO zero means not initialized. UI summary starts at level one; neither a
    # level cap nor a prestige award is an acceptable new-character fallback.
    experience.update(CurrentExperience=0, CurrentLevel=1, PrestigeLevel=0)
    payload['quests'] = initial_seed()
    payload['questLines'] = []
    return payload
