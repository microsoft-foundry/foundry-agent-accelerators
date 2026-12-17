import React from 'react';
import {Badge} from '@fluentui/react-components';
import {Star12Filled} from '@fluentui/react-icons';
import {type Accelerator, isNew, labelFor, useCatalog} from './catalog';
import styles from './shared.module.css';

export default function Badges({acc}: {acc: Accelerator}) {
  const catalog = useCatalog();
  if (acc.status === 'coming-soon') {
    return (
      <span className={styles.badges}>
        <Badge appearance="outline" color="informative">
          Coming soon
        </Badge>
      </span>
    );
  }
  return (
    <span className={styles.badges}>
      {acc.featured && (
        <Badge appearance="filled" color="brand" icon={<Star12Filled />}>
          Featured
        </Badge>
      )}
      {isNew(acc) && (
        <Badge appearance="tint" color="success">
          New
        </Badge>
      )}
      {acc.maturity && (
        <Badge appearance="tint" color={acc.maturity === 'ga' ? 'success' : 'warning'}>
          {labelFor(catalog, 'maturity', acc.maturity)}
        </Badge>
      )}
    </span>
  );
}
