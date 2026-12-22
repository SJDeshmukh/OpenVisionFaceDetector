import test from 'node:test';
import assert from 'node:assert/strict';

import { strongestUniqueAutoSuggestions } from './faceAutoMapping.js';

test('only the strongest above-threshold crop maps to one student per image', () => {
  const similarities = [.504, .86, .537, .565, .543];
  const faces = similarities.map((similarity, globalIndex) => ({
    globalIndex,
    itemId: 'classroom-photo',
    sharpness: 100,
    pose_yaw: 0,
    suggestions: [{ person_id: 11, name: 'jayant', similarity }],
  }));

  const winners = strongestUniqueAutoSuggestions(faces, .675);

  assert.equal(winners.size, 1);
  assert.equal(winners.get(1)?.person_id, 11);
  assert.equal(winners.get(1)?.similarity, .86);
});

test('the same student can map once in each different source image', () => {
  const faces = [
    { globalIndex: 0, itemId: 'photo-a', sharpness: 100, suggestions: [{ person_id: 11, similarity: .81 }] },
    { globalIndex: 1, itemId: 'photo-b', sharpness: 100, suggestions: [{ person_id: 11, similarity: .82 }] },
  ];

  const winners = strongestUniqueAutoSuggestions(faces, .675);

  assert.deepEqual([...winners.keys()], [0, 1]);
});

test('the strongest above-threshold blurred crop wins', () => {
  const faces = [
    { globalIndex: 0, itemId: 'photo', sharpness: 8, suggestions: [{ person_id: 11, similarity: .68 }] },
    { globalIndex: 1, itemId: 'photo', sharpness: 8, suggestions: [{ person_id: 11, similarity: .781 }] },
  ];

  const winners = strongestUniqueAutoSuggestions(faces, .675);

  assert.deepEqual([...winners.keys()], [1]);
});

test('an above-threshold model result maps even when quality metadata warns', () => {
  const faces = [
    { globalIndex: 0, itemId: 'photo', sharpness: 100, pose_yaw: -.60, suggestions: [{ person_id: 11, similarity: .95 }] },
  ];

  assert.equal(strongestUniqueAutoSuggestions(faces, .675).size, 1);
});
