import json
import unittest
from pathlib import Path

from globalsim import (Aptitude, ChampionsMeeting, EffectType, PreparedRace, ProcProbe, ProcReport, RaceBuilder,
                       Skill, SkillEffect, Strategy, Uma, UmaBuilder, ValueUsage, estimate_procs)

ROOT = Path(__file__).resolve().parent.parent


def runner(uma, *skills, wisdom=900):
    builder = (UmaBuilder(uma)
               .stats(speed=1200, stamina=900, power=1000, guts=600, wisdom=wisdom)
               .strategy(Strategy.PACE_CHASER)
               .aptitudes(distance=Aptitude.A, surface=Aptitude.A, strategy=Aptitude.A))
    for skill in skills:
        builder.skill(skill)
    return builder


def race():
    # No seed: estimate_procs supplies its own seeds.
    return (RaceBuilder.champions_meeting(ChampionsMeeting.TAURUS_CUP)
            .runners([runner(Uma.SPECIAL_WEEK, Skill.PROFESSOR_OF_CURVATURE), runner(Uma.OGURI_CAP),
                      runner(Uma.SPECIAL_WEEK, wisdom=50)]))


class ProcProbeTests(unittest.TestCase):
    def test_constructors(self):
        probe = ProcProbe.skill(0, Skill.PROFESSOR_OF_CURVATURE)
        self.assertEqual(probe.to_dict(), {'horseIndex': 0, 'skillId': '200331',
                                           'label': 'Professor of Curvature'})
        self.assertEqual(ProcProbe.skill(1, '200331', wisdom_check=False).to_dict()['wisdomCheck'], False)
        probe = ProcProbe.condition(2, 'phase==1', precondition='phase==0', label='x')
        self.assertEqual(probe.to_dict(), {'horseIndex': 2, 'condition': 'phase==1', 'precondition': 'phase==0',
                                           'wisdomCheck': True, 'label': 'x'})

    def test_effect_options(self):
        boost = SkillEffect(EffectType.TARGET_SPEED, 0.35)
        self.assertEqual(boost.to_dict(), {'type': 27, 'modifier': 3500, 'target': 1})
        self.assertEqual(SkillEffect(EffectType.RECOVERY, 0.055).to_dict()['modifier'], 550)
        self.assertEqual(SkillEffect(27, -0.15).type, EffectType.TARGET_SPEED)
        scaled = SkillEffect(EffectType.TARGET_SPEED, 0.35, usage=ValueUsage.LEARNED_SKILLS)
        self.assertEqual(scaled.to_dict(), {'type': 27, 'modifier': 3500, 'target': 1, 'valueUsage': 2})
        with self.assertRaises(ValueError):
            SkillEffect(EffectType.TARGET_SPEED, 0.35, usage=99)
        probe = ProcProbe.condition(0, 'phase==2', effects=[boost], duration=3, cooldown=30)
        self.assertEqual(probe.to_dict(), {'horseIndex': 0, 'condition': 'phase==2', 'wisdomCheck': True,
                                           'duration': 3, 'cooldown': 30, 'effects': [boost.to_dict()]})
        probe = ProcProbe.skill(1, Skill.PROFESSOR_OF_CURVATURE, effects=True, level=4)
        self.assertEqual((probe.to_dict()['effects'], probe.to_dict()['level']), (True, 4))

    def test_invalid_probes(self):
        for make in (lambda: ProcProbe.condition(0, ''), lambda: ProcProbe.condition(-1, 'phase==1'),
                     lambda: ProcProbe.skill(0, 'abc'), lambda: ProcProbe(0),
                     lambda: ProcProbe(0, skill_id='1', expression='phase==1')):
            with self.subTest(), self.assertRaises(ValueError):
                make()
        with self.assertRaises(TypeError):
            ProcProbe.skill(0, True)
        boost = SkillEffect(EffectType.TARGET_SPEED, 0.35)
        for make in (lambda: SkillEffect(99, 1.0), lambda: SkillEffect(EffectType.SPEED, float('nan')),
                     lambda: ProcProbe.condition(0, 'phase==1', duration=3),
                     lambda: ProcProbe.condition(0, 'phase==1', cooldown=0),
                     lambda: ProcProbe.condition(0, 'phase==1', effects=[boost], duration=-1),
                     lambda: ProcProbe.skill(0, Skill.PROFESSOR_OF_CURVATURE, level=2),
                     lambda: ProcProbe.skill(0, Skill.PROFESSOR_OF_CURVATURE, effects=True, level=11)):
            with self.subTest(), self.assertRaises(ValueError):
                make()
        with self.assertRaises(TypeError):
            ProcProbe.condition(0, 'phase==1', effects=[{'type': 27}])


class EstimateProcsTests(unittest.TestCase):
    def test_conditions_skills_and_lottery(self):
        report = estimate_procs(race(), [
            ProcProbe.condition(1, 'phase>=0', wisdom_check=False, label='always'),
            ProcProbe.condition(1, 'phase==1&phase==2', wisdom_check=False),
            ProcProbe.condition(2, 'phase>=0'),
            ProcProbe.skill(0, Skill.PROFESSOR_OF_CURVATURE),
            ProcProbe.skill(1, Skill.PROFESSOR_OF_CURVATURE),
        ], samples=8, threads=2)
        self.assertIsInstance(report, ProcReport)
        self.assertEqual(report.samples, 8)
        always, never, low_wit, owned, hypothetical = report
        self.assertEqual((always.proc_rate, always.mode, always.wisdom_check), (1.0, 'probe', False))
        self.assertEqual(always.proc_interval[1], 1.0)
        self.assertGreaterEqual(always.first_activation_position.min, 0)
        self.assertEqual((never.proc_rate, never.first_activation_time), (0.0, None))
        # Wisdom 50 is at the lottery's 20% floor.
        self.assertEqual(low_wit.condition_rate, 1.0)
        self.assertEqual(low_wit.wisdom_chance, 0.2)
        self.assertAlmostEqual(low_wit.proc_rate, 0.2)
        self.assertEqual((owned.mode, owned.condition_rate, owned.wisdom_check), ('observed', None, None))
        self.assertEqual(owned.skill, Skill.PROFESSOR_OF_CURVATURE)
        self.assertEqual(hypothetical.mode, 'probe')
        self.assertTrue(hypothetical.wisdom_check)
        text = str(report)
        self.assertIn('Proc chances', text)
        self.assertIn('Oguri Cap', text)

    def test_effects_add_a_real_skill(self):
        boost = SkillEffect(EffectType.TARGET_SPEED, 0.5)
        report = estimate_procs(race(), [
            ProcProbe.condition(1, 'phase==0', effects=[boost], duration=30, wisdom_check=False, label='boost'),
            ProcProbe.skill(1, Skill.PROFESSOR_OF_CURVATURE, effects=True, level=3),
            ProcProbe.condition(1, 'phase>=0', wisdom_check=False, cooldown=5),
        ], samples=4)
        boost_estimate, added, repeating = report
        self.assertEqual((boost_estimate.mode, boost_estimate.proc_rate), ('added', 1.0))
        self.assertIsNone(boost_estimate.wisdom_check)
        self.assertIsNone(boost_estimate.condition_rate)
        self.assertEqual((added.mode, added.skill), ('added', Skill.PROFESSOR_OF_CURVATURE))
        # Learned-skill scaling, 1.8 base seconds.
        scaled = estimate_procs(race(), [ProcProbe.condition(
            0, 'phase>=0', wisdom_check=False, duration=1.8,
            effects=[SkillEffect(EffectType.TARGET_SPEED, 0.35, usage=ValueUsage.LEARNED_SKILLS)])], samples=2)
        self.assertEqual((scaled[0].mode, scaled[0].proc_rate), ('added', 1.0))
        # A 5 s base cooldown on an always-true condition fires more than once per race.
        self.assertGreater(repeating.activations, 4)

    def test_observed_rate_matches_the_races(self):
        request = race().seed(1).build()
        report = estimate_procs(request, [ProcProbe.skill(0, Skill.PROFESSOR_OF_CURVATURE)], seeds=[5, 6, 7, 8])
        with PreparedRace(request) as prepared:
            fired = sum(any(e['horseIndex'] == 0 and e['skillId'] == 200331
                            for e in prepared.run(seed).metadata['skillEvents']) for seed in (5, 6, 7, 8))
        self.assertEqual(report[0].activated_seeds, fired)

    def test_probes_are_independent(self):
        # Each probe runs in its own copy of the race, so a probe that draws
        # random numbers (a *_random condition) cannot shift another's estimate.
        probe = ProcProbe.condition(1, 'order_rate<=50&remain_distance<=400', wisdom_check=False)
        alone = estimate_procs(race(), [probe], samples=6)
        together = estimate_procs(race(), [ProcProbe.condition(1, 'phase==1&corner_random==1'), probe], samples=6)
        self.assertEqual(alone[0], together[1])

    def test_race_statistics(self):
        # Without probes the report is the usual race statistics alone.
        report = estimate_procs(race(), samples=6)
        self.assertEqual(report.probes, ())
        self.assertEqual(len(report.results), 3)
        self.assertAlmostEqual(sum(r.win_rate for r in report.results), 1.0)
        prepared = PreparedRace(race().seed(1).build())
        times = [prepared.run(seed).metadata['results'][1]['finishTimeRaw'] for seed in range(1, 7)]
        prepared.close()
        stats = report.results[1]['finishTimeRaw']
        self.assertEqual(stats.count, 6)
        self.assertAlmostEqual(stats.mean, sum(times) / 6, places=9)
        self.assertEqual((stats.min, stats.max), (min(times), max(times)))
        self.assertEqual(len(report.results[0].place_rates), 3)
        self.assertIn('Race results (6 races)', str(report))
        # Probes add proc chances; an added skill also reports its own race.
        report = estimate_procs(race(), [
            ProcProbe.condition(0, 'phase==1', wisdom_check=False),
            ProcProbe.condition(0, 'phase==0', wisdom_check=False, duration=30,
                                effects=[SkillEffect(EffectType.TARGET_SPEED, 0.5)])], samples=4)
        self.assertIsNone(report[0].results)
        self.assertEqual(len(report[1].results), 3)
        self.assertLess(report[1].results[0]['finishTimeRaw'].mean, report.results[0]['finishTimeRaw'].mean)
        text = str(report)
        self.assertIn('Proc chances', text)
        self.assertIn('With added skills', text)

    def test_validated_example_request(self):
        line = (ROOT / 'examples' / 'v77-race.jsonl').read_text().splitlines()[0]
        report = estimate_procs(line, [ProcProbe.condition(0, 'phase==1&corner!=0')], samples=4)
        self.assertEqual(report[0].condition_rate, 1.0)
        self.assertEqual(json.loads(line)['horses'][0].get('skills'), [])

    def test_errors(self):
        for probes, message in (
                ([ProcProbe.condition(7, 'phase==1')], 'horseIndex'),
                ([ProcProbe.condition(0, 'no_such_condition==1')], 'cannot build'),
                ([ProcProbe.skill(0, 1)], 'not in the race'),
                ([ProcProbe.skill(0, Skill.PROFESSOR_OF_CURVATURE, wisdom_check=True)], 'wisdomCheck'),
                ([ProcProbe.skill(0, Skill.PROFESSOR_OF_CURVATURE, effects=True)], 'already has'),
                ([ProcProbe.skill(1, Skill.PROFESSOR_OF_CURVATURE, effects=True, wisdom_check=False)],
                 'cannot be overridden')):
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                estimate_procs(race(), probes, samples=2)
        with self.assertRaises(TypeError):
            estimate_procs(race(), ['phase==1'], samples=2)
        with self.assertRaises(TypeError):
            estimate_procs(42, [ProcProbe.condition(0, 'phase==1')])


if __name__ == '__main__':
    unittest.main()
