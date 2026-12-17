import React from 'react';
import {Tooltip} from '@fluentui/react-components';
import {
  BookDatabase20Regular,
  BoxMultiple20Regular,
  Cloud20Regular,
  Database20Regular,
  Flash20Regular,
  Mic20Regular,
  Pulse20Regular,
  Search20Regular,
  Sparkle20Regular,
  Stack20Regular,
} from '@fluentui/react-icons';
import {labelFor, useCatalog} from './catalog';
import styles from './shared.module.css';

const ICONS: Record<string, React.ComponentType> = {
  foundry: Sparkle20Regular,
  knowledge: BookDatabase20Regular,
  search: Search20Regular,
  events: Flash20Regular,
  queue: Stack20Regular,
  container: BoxMultiple20Regular,
  storage: Database20Regular,
  monitor: Pulse20Regular,
  voice: Mic20Regular,
};

export function ServiceIcon({id}: {id: string}) {
  const catalog = useCatalog();
  const entry = catalog.taxonomy.services.find((s) => s.id === id);
  const Icon = ICONS[entry?.icon ?? ''] ?? Cloud20Regular;
  return (
    <Tooltip content={labelFor(catalog, 'services', id)} relationship="label">
      <span className={styles.serviceIcon} tabIndex={0}>
        <Icon />
      </span>
    </Tooltip>
  );
}

export default function ServiceIcons({services = [], max = 4}: {services?: string[]; max?: number}) {
  const catalog = useCatalog();
  if (!services.length) return null;
  const shown = services.slice(0, max);
  const rest = services.slice(max);
  return (
    <span className={styles.serviceIcons}>
      {shown.map((s) => (
        <ServiceIcon key={s} id={s} />
      ))}
      {rest.length > 0 && (
        <Tooltip
          content={rest.map((s) => labelFor(catalog, 'services', s)).join(', ')}
          relationship="description">
          <span className={styles.more} tabIndex={0}>
            +{rest.length}
          </span>
        </Tooltip>
      )}
    </span>
  );
}
