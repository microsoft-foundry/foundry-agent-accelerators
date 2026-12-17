import React, {useState} from 'react';
import Layout from '@theme/Layout';
import Link from '@docusaurus/Link';
import {useColorMode} from '@docusaurus/theme-common';
import {
  Button,
  Dialog,
  DialogBody,
  DialogSurface,
  DialogTrigger,
} from '@fluentui/react-components';
import {
  ArrowDownload20Regular,
  Code20Regular,
  Dismiss20Regular,
  FullScreenMaximize20Regular,
  Play20Regular,
  Stop20Regular,
} from '@fluentui/react-icons';
import FluentShell from './FluentShell';
import Badges from './Badges';
import {ServiceIcon} from './ServiceIcons';
import {CompactCard} from './AcceleratorCard';
import {type Accelerator, labelFor, useCatalog} from './catalog';
import styles from './AcceleratorDetail.module.css';

function DemoClip({clip, poster}: {clip: NonNullable<Accelerator['demoClips']>[number]; poster?: string}) {
  const [playing, setPlaying] = useState(false);
  return (
    <figure className={styles.clip}>
      <figcaption className={styles.clipCaption}>
        <div>
          <h3>{clip.title}</h3>
          <p>{clip.description}</p>
        </div>
        <Button
          icon={playing ? <Stop20Regular /> : <Play20Regular />}
          aria-label={`${playing ? 'Stop' : 'Play'} animation: ${clip.title}`}
          onClick={() => setPlaying((current) => !current)}>
          {playing ? 'Stop animation' : 'Play animation'}
        </Button>
      </figcaption>
      {playing ? (
        <img key="animation" src={clip.image} alt={clip.title} />
      ) : poster && (
        <img key="poster" src={poster} alt="Operator console preview" loading="lazy" />
      )}
    </figure>
  );
}

function Diagram({acc}: {acc: Accelerator}) {
  const {colorMode} = useColorMode();
  const src = colorMode === 'dark' && acc.diagramDark ? acc.diagramDark : acc.diagram!;
  const alt = `${acc.title} architecture diagram`;
  return (
    <figure className={styles.diagram}>
      <Dialog>
        <DialogTrigger disableButtonEnhancement>
          <button className={styles.diagramButton} aria-label="Enlarge architecture diagram">
            <img src={src} alt={alt} />
            <span className={styles.enlarge}>
              <FullScreenMaximize20Regular /> Enlarge
            </span>
          </button>
        </DialogTrigger>
        <DialogSurface className={styles.lightbox} aria-label="Architecture diagram">
          <DialogBody className={styles.lightboxBody}>
            <DialogTrigger disableButtonEnhancement>
              <Button className={styles.close} appearance="subtle" icon={<Dismiss20Regular />} aria-label="Close" />
            </DialogTrigger>
            <div className={styles.diagramViewport} role="region" aria-label="Scrollable architecture diagram" tabIndex={0}>
              <img src={src} alt={alt} />
            </div>
          </DialogBody>
        </DialogSurface>
      </Dialog>
      <figcaption>
        <a href={src} download>
          <ArrowDownload20Regular /> Download diagram
        </a>
      </figcaption>
    </figure>
  );
}

function Fact({label, children, className}: {label: string; children: React.ReactNode; className?: string}) {
  if (!children || (Array.isArray(children) && !children.length)) return null;
  return (
    <div className={className ? `${styles.fact} ${className}` : styles.fact}>
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}

function Detail({accelerator: acc}: {accelerator: Accelerator}) {
  const catalog = useCatalog();
  const list = (key: string, ids?: string[]) => ids?.map((i) => labelFor(catalog, key, i)).join(', ');
  const [org, repo] = catalog.repoUrl.replace('https://github.com/', '').split('/');
  const codespacesUrl = `https://codespaces.new/${org}/${repo}?devcontainer_path=${acc.path}/.devcontainer/devcontainer.json`;
  const related = (acc.related ?? [])
    .map((id) => catalog.accelerators.find((a) => a.id === id))
    .filter(Boolean) as Accelerator[];
  const clips = acc.demoClips ?? [];

  return (
    <main>
      <header className={styles.hero}>
        <div className="container">
          <Link to="/" className={styles.crumb}>
            ← All accelerators
          </Link>
          {acc.tagline && <div className={styles.tagline}>{acc.tagline}</div>}
          <h1>{acc.title}</h1>
          <p className={styles.summary}>{acc.summary}</p>
          <Badges acc={acc} />
          <div className={styles.actions}>
            {clips.length > 0 && (
              <Button appearance="primary" as="a" href="#demo">
                See it in action
              </Button>
            )}
            {acc.deploy?.deployToAzureUrl && (
              <Button appearance="primary" as="a" href={acc.deploy.deployToAzureUrl}>
                Deploy to Azure
              </Button>
            )}
            {acc.deploy?.guide && (
              <Button as="a" href={acc.deploy.guide}>
                Deployment guide
              </Button>
            )}
            <Button as="a" href={acc.codeUrl} target="_blank" rel="noopener" icon={<Code20Regular />}>
              View on GitHub
            </Button>
          </div>
        </div>
      </header>

      <div className={`container ${styles.content}`}>
        {clips.length > 0 && (
          <section id="demo" className={styles.section} aria-labelledby="demo-title">
            <h2 id="demo-title">See it in action</h2>
            {clips.map((clip, index) => (
              <DemoClip key={clip.title} clip={clip} poster={index === 0 ? acc.screenshot : undefined} />
            ))}
          </section>
        )}

        {(acc.diagram || !!acc.highlights?.length) && (
          <section className={styles.section} aria-labelledby="architecture-title">
            <h2 id="architecture-title">How it works</h2>
            {acc.diagram && <Diagram acc={acc} />}
            {!!acc.diagramSteps?.length && (
              <details className={styles.disclosure}>
                <summary>Walk through the architecture</summary>
                <ol className={styles.steps}>
                  {acc.diagramSteps.map((step) => <li key={step}>{step}</li>)}
                </ol>
              </details>
            )}
            {!!acc.highlights?.length && (
              <ul className={styles.highlights}>
                {acc.highlights.map((highlight) => <li key={highlight}>{highlight}</li>)}
              </ul>
            )}
          </section>
        )}

        <section className={styles.section} aria-labelledby="resources-title">
          <h2 id="resources-title">Build with this accelerator</h2>
          <div className={styles.resources}>
            <Link href={acc.codeUrl}>Read the full README on GitHub</Link>
            {acc.deploy?.codespaces && <Link href={codespacesUrl}>Open in Codespaces</Link>}
          </div>
          <details className={styles.disclosure}>
            <summary>Technical details</summary>
            <dl className={styles.facts}>
              <Fact label="Azure services" className={styles.services}>
                {!!acc.services?.length && (
                  <ul className={styles.serviceList}>
                    {acc.services.map((s) => (
                      <li key={s}><ServiceIcon id={s} /> {labelFor(catalog, 'services', s)}</li>
                    ))}
                  </ul>
                )}
              </Fact>
              <Fact label="Agent pattern">{labelFor(catalog, 'agentPatterns', acc.agentPattern)}</Fact>
              <Fact label="Models">{list('models', acc.models)}</Fact>
              <Fact label="Language">{list('languages', acc.languages)}</Fact>
              <Fact label="Framework">{list('frameworks', acc.frameworks)}</Fact>
              <Fact label="Infrastructure as code">{list('iac', acc.iac)}</Fact>
              <Fact label="Industries">{list('industries', acc.industries)}</Fact>
              <Fact label="Estimated cost">{acc.estimatedCost}</Fact>
              <Fact label="Deploy time">{acc.deployTime !== 'TBD' && acc.deployTime}</Fact>
              <Fact label="Last updated">{acc.updated}</Fact>
            </dl>
          </details>
        </section>

        {related.length > 0 && (
          <section className={styles.section}>
            <h2>Related accelerators</h2>
            <div className={styles.relatedGrid}>
              {related.map((a) => (
                <CompactCard key={a.id} acc={a} />
              ))}
            </div>
          </section>
        )}
      </div>
    </main>
  );
}

export default function AcceleratorDetail({data}: {data: {accelerator: Accelerator}}) {
  return (
    <Layout title={data.accelerator.title} description={data.accelerator.summary}>
      <FluentShell>
        <Detail {...data} />
      </FluentShell>
    </Layout>
  );
}
