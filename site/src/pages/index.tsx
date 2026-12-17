import React from 'react';
import Layout from '@theme/Layout';
import Link from '@docusaurus/Link';
import useBaseUrl from '@docusaurus/useBaseUrl';
import {Badge} from '@fluentui/react-components';
import {
  ArrowDown20Regular,
  ArrowRight20Regular,
  ArrowRouting24Regular,
  BookOpen24Regular,
  Cloud24Regular,
  Code24Regular,
  FlashFlow24Regular,
  Open20Regular,
  PersonVoice24Regular,
  Sparkle24Regular,
} from '@fluentui/react-icons';
import FluentShell from '@site/src/components/FluentShell';
import {labelFor, useCatalog} from '@site/src/components/catalog';
import styles from './index.module.css';

const patternIcons: Record<string, typeof Sparkle24Regular> = {
  'event-driven': FlashFlow24Regular,
  'real-time': PersonVoice24Regular,
  'multi-agent': ArrowRouting24Regular,
};

const diagramDescriptions: Record<string, string> = {
  'event-driven': 'A record event triggers the agent. The agent proposes an action, the system of record enforces the rules, and a person approves high-risk actions.',
  'front-door': 'A request arrives at a single entry point. The router directs it to the appropriate specialist agent.',
  voice: 'A caller speaks to a real-time voice agent, which responds with speech.',
};

const kit = [
  {Icon: Code24Regular, title: 'Working agent code', description: 'Start with an end-to-end example you can adapt.'},
  {Icon: Cloud24Regular, title: 'Azure infrastructure', description: 'Provision the services with infrastructure as code.'},
  {Icon: BookOpen24Regular, title: 'Scenario and deployment guides', description: 'Run the sample, then bring your own data and rules.'},
];

function Lineup() {
  const catalog = useCatalog();
  const diagramBase = useBaseUrl('/img/lineup/');
  const foundryLogo = useBaseUrl('/img/foundry-logo.png');
  const availableCount = catalog.accelerators.filter((acc) => acc.status === 'available').length;

  return (
    <main className={styles.landing}>
      <header className={styles.hero}>
        <div className={`container ${styles.heroGrid}`}>
          <div>
            <div className={styles.kicker}>Microsoft Foundry</div>
            <h1>Start with a working agent</h1>
            <p className={styles.heroDescription}>
              Choose a reference implementation, run it in Azure, then adapt it to your workflow.
              See what you can deploy today and which accelerator patterns are coming next.
            </p>
            <div className={styles.heroActions}>
              <a href="#accelerators" className={`button ${styles.primaryAction}`}>
                Explore the accelerators <ArrowDown20Regular aria-hidden="true" />
              </a>
              <Link href={catalog.repoUrl} className={`button ${styles.secondaryAction}`}>
                View repository
              </Link>
            </div>
          </div>

          <aside className={styles.kit} aria-labelledby="kit-title">
            <div className={styles.kitHeader}>
              <h2 id="kit-title">Inside an accelerator</h2>
              <img src={foundryLogo} alt="" width={28} height={28} />
            </div>
            <ul className={styles.kitList}>
              {kit.map(({Icon, title, description}) => (
                <li key={title}>
                  <Icon aria-hidden="true" />
                  <div>
                    <strong>{title}</strong>
                    <span>{description}</span>
                  </div>
                </li>
              ))}
            </ul>
          </aside>
        </div>
      </header>

      <section id="accelerators" className={`container ${styles.catalog}`} aria-labelledby="accelerators-title">
        <div className={styles.sectionHeader}>
          <h2 id="accelerators-title">Choose an accelerator</h2>
          <p>{availableCount} available · {catalog.accelerators.length - availableCount} coming soon</p>
        </div>
        <ul className={styles.lineup} aria-label="Accelerators">
          {catalog.accelerators.map((acc) => {
            const available = acc.status === 'available';
            const Icon = (acc.agentPattern && patternIcons[acc.agentPattern]) || Sparkle24Regular;
            const diagramAlt = diagramDescriptions[acc.id];
            return (
              <li key={acc.id} className={styles.card}>
                <div className={styles.banner}>
                  <div className={styles.pattern}>
                    <Icon aria-hidden="true" />
                    <span>{labelFor(catalog, 'agentPatterns', acc.agentPattern)}</span>
                  </div>
                  {diagramAlt && (
                    <img className={styles.diagram} src={`${diagramBase}${acc.id}.svg`} alt={diagramAlt} width={344} height={104} />
                  )}
                </div>
                <div className={styles.content}>
                  <div>
                    <Badge appearance={available ? 'tint' : 'outline'} color={available ? 'success' : 'informative'}>
                      {available ? 'Available' : 'Coming soon'}
                    </Badge>
                    <h3>{acc.title}</h3>
                  </div>
                  <p>{acc.summary}</p>
                  {available ? (
                    <Link
                      to={acc.permalink}
                      className={`button ${styles.cardAction} ${styles.primaryAction}`}
                      aria-label={`Explore the accelerator: ${acc.title}`}>
                      Explore the accelerator <ArrowRight20Regular aria-hidden="true" />
                    </Link>
                  ) : (
                    <Link
                      href={acc.codeUrl}
                      className={`button ${styles.cardAction} ${styles.secondaryAction}`}
                      aria-label={`View on GitHub: ${acc.title}`}>
                      View on GitHub <Open20Regular aria-hidden="true" />
                    </Link>
                  )}
                </div>
              </li>
            );
          })}
        </ul>
      </section>
    </main>
  );
}

export default function Home() {
  return (
    <Layout title="Foundry Agent Accelerators" description="Explore deployable reference implementations for agents on Microsoft Foundry">
      <FluentShell>
        <Lineup />
      </FluentShell>
    </Layout>
  );
}
