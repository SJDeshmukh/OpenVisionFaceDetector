export const eligibleAutoSuggestion = (face, threshold) => {
  const top = Array.isArray(face.suggestions) && face.suggestions.length ? face.suggestions[0] : null;
  if (!top?.person_id || typeof top.similarity !== 'number' || top.similarity < threshold) return null;
  if (typeof face.pose_yaw === 'number' && Math.abs(face.pose_yaw) > 0.55) return null;
  const tooBlurry = typeof face.sharpness === 'number' && face.sharpness < 15;
  if (tooBlurry && top.similarity < Math.min(1, threshold + 0.08)) return null;
  return top;
};

// A student may appear only once in one source image. When several crops
// propose the same identity, select only the strongest above-threshold crop;
// the remaining crops keep the candidate as review information.
export const strongestUniqueAutoSuggestions = (faceRows, threshold) => {
  const winners = new Map();
  faceRows.forEach(face => {
    const top = eligibleAutoSuggestion(face, threshold);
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
