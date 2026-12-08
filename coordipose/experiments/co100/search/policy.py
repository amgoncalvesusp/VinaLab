"""Deterministic, reference-blind development policy for 100 fresh searches."""

from dataclasses import asdict, dataclass, replace


TRIALS = 100
RETENTION_CAP = 9


@dataclass(frozen=True)
class Params:
    conformers: int = 16
    orientations: int = 96
    refine_steps: int = 42
    refine_starts: int = 72
    oo_max: float = 2.65
    co_dist: float = 2.16
    aryl_span: float = 55.0
    vacancy_bias: float = 0.50
    steric_weight: float = 9.0
    polar_weight: float = 1.25
    hydrophobic_weight: float = 0.65
    angle_weight: float = 4.5
    strain_weight: float = 0.25
    rotation_max: float = 24.0
    translation_max: float = 0.24

    def __post_init__(self):
        limits = dict(conformers=(2, 32), orientations=(16, 160), refine_steps=(1, 60),
                      refine_starts=(2, 96), oo_max=(2.55, 2.91), co_dist=(2.01, 2.30),
                      aryl_span=(10.0, 145.0), vacancy_bias=(0.0, 1.0),
                      steric_weight=(3.0, 19.0), polar_weight=(0.35, 2.5),
                      hydrophobic_weight=(0.20, 1.3), angle_weight=(1.5, 10.0),
                      strain_weight=(0.08, 0.8), rotation_max=(8.0, 46.0),
                      translation_max=(0.07, 0.37))
        for name, (lo, hi) in limits.items():
            value = getattr(self, name)
            if not lo <= value <= hi:
                raise ValueError(f'{name} outside predeclared range {lo}–{hi}')
            if isinstance(lo, int) and isinstance(hi, int) and type(value) is not int:
                raise ValueError(f'{name} must be an integer')


PERTURB = (
    ('oo_max', 0.055, 2.57, 2.90), ('co_dist', 0.055, 2.02, 2.29),
    ('aryl_span', 17.0, 15.0, 135.0), ('vacancy_bias', 0.16, 0.08, 0.90),
    ('steric_weight', 2.5, 4.0, 18.0), ('polar_weight', 0.35, 0.4, 2.4),
    ('hydrophobic_weight', 0.15, 0.25, 1.25), ('angle_weight', 1.65, 1.7, 9.7),
    ('strain_weight', 0.105, 0.09, 0.78), ('rotation_max', 7.0, 10.0, 44.0),
    ('translation_max', 0.045, 0.08, 0.36), ('conformers', 3, 6, 24),
    ('orientations', 16, 32, 128), ('refine_steps', 7, 14, 56),
    ('refine_starts', 12, 24, 84),
)
BY_NAME = {row[0]: row for row in PERTURB}


def seed_for(trial):
    if not 1 <= trial <= TRIALS:
        raise ValueError('Trial index must be 1–100')
    return 120001 + 97 * trial


def merit(quality):
    score = quality.get('best_canonical_field')
    return (min(3, quality['modes']), -score if score is not None else -1000.0,
            quality['survival_fraction'])


def perturb(base, name, sign):
    _, delta, lo, hi = BY_NAME[name]
    old = getattr(base, name)
    value = old + sign * delta
    if not lo <= value <= hi:
        value = old - sign * delta
    return type(old)(round(min(hi, max(lo, value)), 6))


def reaction(diagnostics, cycle):
    rejected = diagnostics['rejected']
    if diagnostics['survival_fraction'] < 0.12:
        if rejected.get('clash', 0) >= max(rejected.get('chelate_geometry', 0),
                                           rejected.get('strain', 0)):
            return ('steric_weight', 1) if cycle % 2 else ('refine_starts', 1)
        if rejected.get('strain', 0) > rejected.get('chelate_geometry', 0):
            return ('aryl_span', -1) if cycle % 2 else ('oo_max', 1)
        return ('angle_weight', 1) if cycle % 2 else ('co_dist', 1)
    if diagnostics['modes'] < RETENTION_CAP:
        return ('aryl_span', 1) if cycle % 2 else ('orientations', 1)
    return ('polar_weight', 1) if cycle % 2 else ('translation_max', -1)


def next_trial(history):
    if not history:
        return Params(), dict(previous_trial=None, parent_trial=None, changed={},
                              rule='default generic bidentate setup')
    previous = history[-1]
    trial = previous['trial'] + 1
    parent = max(history, key=lambda item: merit(item['diagnostics']))
    base = Params(**parent['params'])
    main_name, main_sign = reaction(previous['diagnostics'], trial)
    exploration = [item for item in PERTURB if item[0] != main_name]
    secondary_name = exploration[(trial - 2) % len(exploration)][0]
    secondary_sign = 1 if ((trial - 2) // len(exploration) + trial) % 2 else -1
    changes = {main_name: perturb(base, main_name, main_sign),
               secondary_name: perturb(base, secondary_name, secondary_sign)}
    params = replace(base, **changes)
    if asdict(params) == previous['params']:
        changes['vacancy_bias'] = perturb(base, 'vacancy_bias', -1)
        params = replace(base, **changes)
    return params, dict(previous_trial=previous['trial'], parent_trial=parent['trial'],
                        diagnostics_used=previous['diagnostics'],
                        rule='react to previous feasibility and perturb a second parameter on a fixed cycle',
                        changed={name: {'from': getattr(base, name), 'to': value}
                                 for name, value in changes.items()})
