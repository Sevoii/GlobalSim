import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { describe, it } from 'node:test';
import { PreparedRace, estimateProcs } from 'globalsim';

// The validated v77 configuration: retail runtime with world geometry.
const request = JSON.parse(readFileSync(new URL('../../examples/v77-race.jsonl', import.meta.url), 'utf8').trim());

describe('estimateProcs', () => {
  it('reports certain, impossible and lottery-scaled conditions', async () => {
    const report = await estimateProcs(request, {
      samples: 6,
      probes: [
        { horseIndex: 0, condition: 'phase>=0', wisdomCheck: false, label: 'always' },
        { horseIndex: 1, condition: 'phase==1&phase==2', wisdomCheck: false },
        { horseIndex: 2, condition: 'phase==1&corner!=0' },
      ],
    });
    assert.equal(report.samples, 6);
    const [always, never, checked] = report.probes;
    assert.equal(always.label, 'always');
    assert.equal(always.procRate, 1);
    assert.ok(always.firstActivationPosition.min >= 0);
    assert.equal(never.procRate, 0);
    assert.equal(never.firstActivationTime, null);
    assert.equal(checked.conditionRate, 1);
    assert.ok(checked.wisdomChance > 0.2 && checked.wisdomChance < 1);
    assert.equal(checked.procRate, checked.wisdomChance);
  });

  it('summarizes every runner like a normal batch of races', async () => {
    const report = await estimateProcs(request, { seeds: [1, 2, 3] });
    assert.deepEqual(report.probes, []);
    assert.equal(report.results.length, request.horses.length);
    const race = await PreparedRace.create(request);
    const times = [1, 2, 3].map((seed) => race.runResults(seed).results[0].finishTimeRaw);
    race.close();
    const stats = report.results[0].stats.finishTimeRaw;
    assert.equal(stats.count, 3);
    assert.ok(Math.abs(stats.mean - times.reduce((a, b) => a + b) / 3) < 1e-9);
    assert.equal(stats.min, Math.min(...times));
    assert.ok(Math.abs(report.results.reduce((sum, runner) => sum + runner.winRate, 0) - 1) < 1e-12);
    assert.equal(typeof report.results[0].rates.hpEmptyOnRace, 'number');
  });

  it('observes owned skills without changing the race', async () => {
    const owned = { ...request, horses: request.horses.map((horse, i) => (i ? horse : { ...horse, skills: ['200331'] })) };
    const report = await estimateProcs(owned, { seeds: [3, 4, 5], probes: [{ horseIndex: 0, skillId: 200331 }] });
    const [estimate] = report.probes;
    assert.equal(estimate.mode, 'observed');
    assert.equal(estimate.wisdomCheck, null);
    const race = await PreparedRace.create(owned);
    const fired = [3, 4, 5].filter((seed) => race.runResults(seed).skillEvents
      .some((event) => event.horseIndex === 0 && event.skillId === 200331)).length;
    race.close();
    assert.equal(estimate.activatedSeeds, fired);
  });

  it('adds probes with effects as real skills', async () => {
    const report = await estimateProcs(request, {
      seeds: [1, 2],
      probes: [
        { horseIndex: 0, condition: 'phase==0', wisdomCheck: false, duration: 30,
          effects: [{ type: 27, modifier: 5000 }], label: 'boost' },
        { horseIndex: 1, skillId: 200331, effects: true, level: 3 },
      ],
    });
    const [boost, added] = report.probes;
    assert.equal(boost.mode, 'added');
    assert.equal(boost.procRate, 1);
    assert.equal(boost.conditionRate, null);
    assert.equal(added.mode, 'added');
    assert.equal(added.skillId, '200331');
    assert.equal(boost.results.length, request.horses.length);
  });

  it('rejects invalid queries', async () => {
    await assert.rejects(estimateProcs(request, { probes: {} }), /probes must be an array/);
    await assert.rejects(estimateProcs(request, { probes: [{ horseIndex: 99, condition: 'phase==1' }] }), /horseIndex/);
    await assert.rejects(estimateProcs(request, { seeds: [1.5], probes: [{ horseIndex: 0, condition: 'phase==1' }] }),
      /safe integer/);
    await assert.rejects(estimateProcs(request, { probes: [{ horseIndex: 0, condition: 'phase==1',
      effects: [{ type: 99, modifier: 1 }] }] }), /unsupported effect type/);
    await assert.rejects(estimateProcs(request, { threads: 2, probes: [{ horseIndex: 0, condition: 'phase==1' }] }),
      /Web Workers/);
  });
});
