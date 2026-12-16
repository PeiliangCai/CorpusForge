export function movePanelTab<Id>(ids: Id[], source: Id, target: Id, after: boolean): Id[] {
  if (source === target || !ids.includes(source) || !ids.includes(target)) return ids;
  const result = ids.filter(id => id !== source);
  result.splice(result.indexOf(target) + (after ? 1 : 0), 0, source);
  return result;
}
