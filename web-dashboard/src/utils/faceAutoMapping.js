export const AUTO_MAP_MIN_SIMILARITY = 0.58;

export const eligibleAutoSuggestion = (face, minSimilarity = AUTO_MAP_MIN_SIMILARITY) => {
  const top = Array.isArray(face.suggestions) && face.suggestions.length ? face.suggestions[0] : null;
  if (!top?.person_id || typeof top.similarity !== 'number') return null;
  if (!Number.isFinite(top.similarity) || top.similarity < minSimilarity) return null;
  return top;
};

// A student may appear only once in one source image. When several crops
// propose the same identity, select only the strongest crop. Confidence and
// quality remain review information, but weak candidates stay unassigned.
export const strongestUniqueAutoSuggestions = (faceRows, minSimilarity = AUTO_MAP_MIN_SIMILARITY) => {
  const winners = new Map();
  faceRows.forEach(face => {
    const top = eligibleAutoSuggestion(face, minSimilarity);
    if (!top) return;
    const sourceImage = String(face.itemId || face.item_id || 'current-image');
    const identityKey = `${sourceImage}:${String(top.person_id)}`;
    const current = winners.get(identityKey);
    if (!current || Number(top.similarity) > Number(current.top.similarity)) {
      winners.set(identityKey, { face, top });
    }
  });
  return new Map([...winners.values()].map(({ face, top }) => [face.globalIndex, top]));
};
