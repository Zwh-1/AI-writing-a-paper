import { lazy } from 'react';

export const RulesWorkspace = lazy(() => import('../RulesWorkspace'));
export const MaterialsWorkspace = lazy(() => import('../materials/MaterialsWorkspace'));
export const AgentWriting = lazy(() => import('../AgentWriting'));
export const ReferencesWorkspace = lazy(() => import('../references/ReferencesWorkspace'));
export const ResearchStudio = lazy(() => import('../studio/Studio'));
export const ProductWorkspace = lazy(() => import('../products/ProductWorkspace'));
export const MCPWorkspace = lazy(() => import('../settings/MCPSettings'));
