/** Resource names shared by mutation events and query invalidation. */
export type ResourceKind = 'projects' | 'tasks' | 'files' | 'rules' | 'references' | 'sections' | 'facts' | 'artifacts' | 'reading' | 'knowledge' | 'research' | 'settings' | 'exports' | 'billing';
const paths: [RegExp, ResourceKind[]][] = [
  [/\/work-assistant(?:\/|\?|$)/, ["research","files","sections","tasks","knowledge","rules","references"]],
  [/\/tasks(?:\/|\?|$)/, ['tasks']],
  [/\/(?:files|pages|source-units|materials)(?:\/|\?|$)/, ['files','reading','knowledge']],
  [/\/(?:rules|rule-packages)(?:\/|\?|$)/, ['rules']],
  [/\/(?:references|bibliography|literature)(?:\/|\?|$)/, ['references','reading']],
  [/\/(?:sections|outline|revisions)(?:\/|\?|$)/, ['sections']],
  [/\/facts(?:\/|\?|$)/, ['facts']],
  [/\/(?:artifacts|assets|paper-visuals|visuals)(?:\/|\?|$)/, ['artifacts']],
  [/\/(?:knowledge|evidence-knowledge|knowledge-base)(?:\/|\?|$)/, ['knowledge']],
  [/\/(?:reading|document-reading|reader)(?:\/|\?|$)/, ['reading']],
  [/\/(?:exports|format|template|frontmatter)(?:\/|\?|$)/, ['exports']],
  [/\/(?:expenses|usage|budget|billing)(?:\/|\?|$)/, ['billing']],
  [/\/(?:settings|model-profiles|deepseek|skills)(?:\/|\?|$)/, ['settings']],
];
export function resourcesForPath(path: string): ResourceKind[] {
  const found = paths.find(([expression]) => expression.test(path));
  if (found) return found[1];
  return /\/projects(?:\?|$|\/[^/]+$)/.test(path) ? ['projects'] : ['research'];
}
const dependencies: Partial<Record<ResourceKind, ResourceKind[]>> = {
  projects: ['projects'], tasks: ['tasks'], files: ['files','reading','knowledge','artifacts'],
  rules: ['rules','files'], references: ['references','reading','files'],
  sections: ['sections','rules','facts','references','artifacts'], facts: ['facts','files','artifacts'],
  artifacts: ['artifacts','files'], reading: ['reading','files','references'], knowledge: ['knowledge','files','reading'],
  exports: ['exports','sections','rules','references','artifacts','settings'], billing: ['billing','tasks'],
};
export function affectedResource(path: string | null, detail: {project_id?: string; path?: string; resources?: string[]}) {
  if (!path) return false;
  const project = path.match(/\/projects\/([^/?]+)/)?.[1];
  if (project && detail.project_id && detail.project_id !== project) return false;
  if (!detail.path && !detail.resources?.length) return true;
  const changed = new Set(detail.resources?.length ? detail.resources : resourcesForPath(detail.path!));
  if (changed.has('projects') || /\/(?:writing-live|writing-link|research-map|readiness)(?:\?|$)/.test(path)) return true;
  return resourcesForPath(path).some(resource => (dependencies[resource] || [resource]).some(value => changed.has(value)));
}
