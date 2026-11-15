const span = (first: number, last: number) => Array.from({ length: last - first + 1 }, (_, index) => 'M' + String(first + index).padStart(2, '0'));
export const mcpContexts: Record<string, string[]> = {
  overview: ['M19', 'M20', 'M48', 'M50'],
  materials: [...span(1, 5), 'M49'],
  rules: [...span(6, 8), 'M49'],
  references: [...span(9, 18), 'M41'],
  outline: span(19, 21),
  editor: ['M15', 'M23', ...span(28, 31), 'M39'],
  'agent-writing': ['M21', 'M22', ...span(35, 37), 'M40'],
  research: [...span(32, 38), 'M48'],
  studio: ['M14', 'M15', ...span(24, 28), 'M31', 'M53'],
  products: ['M25', 'M31', 'M38', 'M52'],
  advanced: ['M04', 'M05', 'M16', 'M32', 'M34', 'M37', 'M38', 'M42', 'M46', 'M47'],
  review: ['M08', 'M11', ...span(39, 41)],
  exports: ['M07', 'M29', 'M38', ...span(42, 45), 'M47'],
  settings: span(1, 53),
  models: [],
};
