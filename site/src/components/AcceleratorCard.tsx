import React from 'react';
import Link from '@docusaurus/Link';
import clsx from 'clsx';
import {Card, CardFooter, CardHeader} from '@fluentui/react-components';
import {Open16Regular} from '@fluentui/react-icons';
import ServiceIcons from './ServiceIcons';
import Badges from './Badges';
import type {Accelerator} from './catalog';
import styles from './shared.module.css';

function Title({acc}: {acc: Accelerator}) {
  if (acc.status !== 'available') return <span className={styles.cardTitle}>{acc.title}</span>;
  return (
    <Link to={acc.permalink} className={clsx(styles.cardTitle, styles.stretched)}>
      {acc.title}
    </Link>
  );
}

function ComingSoonFooter({acc}: {acc: Accelerator}) {
  return (
    <a className={styles.watchLink} href={acc.codeUrl} target="_blank" rel="noopener">
      Track progress <Open16Regular />
    </a>
  );
}

/** Spec card from the build brief: title, 3-line summary, up to 4 service icons, badges. */
export function CompactCard({acc}: {acc: Accelerator}) {
  const soon = acc.status === 'coming-soon';
  return (
    <Card className={clsx(styles.card, soon && styles.soon)} appearance={soon ? 'outline' : 'filled-alternative'}>
      <CardHeader header={<Title acc={acc} />} description={<Badges acc={acc} />} />
      <p className={styles.clamp3}>{acc.summary}</p>
      <CardFooter className={styles.cardFooter}>
        {soon ? <ComingSoonFooter acc={acc} /> : <ServiceIcons services={acc.services} />}
      </CardFooter>
    </Card>
  );
}
