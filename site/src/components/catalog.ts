import {usePluginData} from '@docusaurus/useGlobalData';
import type {Accelerator, CatalogData} from '../../plugins/accelerators';

export type {Accelerator};

export function useCatalog(): CatalogData {
  return usePluginData('accelerators') as CatalogData;
}

export function labelFor(catalog: CatalogData, key: string, id?: string): string {
  if (!id) return '';
  return catalog.taxonomy[key]?.find((t) => t.id === id)?.label ?? id;
}

const NEW_DAYS = 60;
export function isNew(acc: Accelerator): boolean {
  if (!acc.updated || acc.status !== 'available') return false;
  return (Date.now() - new Date(acc.updated).getTime()) / 86_400_000 <= NEW_DAYS;
}
