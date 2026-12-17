import fs from 'node:fs';
import path from 'node:path';
import yaml from 'js-yaml';
import Ajv from 'ajv';
import type {LoadContext, Plugin} from '@docusaurus/types';

export type TaxonomyEntry = {id: string; label: string; icon?: string};
export type Taxonomy = Record<string, TaxonomyEntry[]>;

export type Accelerator = {
  id: string;
  title: string;
  tagline?: string;
  summary: string;
  status: 'available' | 'coming-soon';
  path?: string;
  repo?: string;
  deploy?: {guide?: string; deployToAzureUrl?: string; codespaces?: boolean};
  diagram?: string;
  diagramDark?: string;
  diagramSteps?: string[];
  screenshot?: string;
  demoClips?: {title: string; image: string; description: string}[];
  highlights?: string[];
  useCases?: string[];
  industries?: string[];
  agentPattern?: string;
  services?: string[];
  models?: string[];
  languages?: string[];
  frameworks?: string[];
  iac?: string[];
  maturity?: string;
  featured?: boolean;
  owners?: string[];
  updated?: string;
  estimatedCost?: string;
  deployTime?: string;
  related?: string[];
  // Derived at build time.
  codeUrl: string;
  permalink: string;
};

export type CatalogData = {accelerators: Accelerator[]; taxonomy: Taxonomy; repoUrl: string};

type Options = {repoUrl: string; branch?: string};

// Facet field -> taxonomy key.
const FACETS: Record<string, string> = {
  useCases: 'useCases',
  industries: 'industries',
  agentPattern: 'agentPatterns',
  services: 'services',
  models: 'models',
  languages: 'languages',
  frameworks: 'frameworks',
  iac: 'iac',
  maturity: 'maturity',
};

function fail(file: string, msg: string): never {
  throw new Error(`[accelerators] ${file}: ${msg}`);
}

function copyAsset(srcDir: string, rel: string, destDir: string, publicBase: string): string {
  const src = path.resolve(srcDir, rel);
  const dest = path.join(destDir, rel);
  fs.mkdirSync(path.dirname(dest), {recursive: true});
  fs.copyFileSync(src, dest);
  return `${publicBase}/${rel}`.replace(/\\/g, '/');
}

export default function acceleratorsPlugin(context: LoadContext, options: Options): Plugin<CatalogData> {
  const repoRoot = path.resolve(context.siteDir, '..');
  const branch = options.branch ?? 'main';
  const accDir = path.join(repoRoot, 'accelerators');
  const schemaPath = path.join(repoRoot, 'schema', 'accelerator.schema.json');
  const taxonomyPath = path.join(repoRoot, 'schema', 'taxonomy.yaml');
  // Assets are copied under static/ so both `start` and `build` serve them. This folder is gitignored.
  const staticOut = path.join(context.siteDir, 'static', 'accelerators');

  return {
    name: 'accelerators',

    getPathsToWatch() {
      return [`${accDir}/*/accelerator.yaml`, `${accDir}/*/README.md`, `${accDir}/*/docs/**/*.{md,gif,png,svg}`, schemaPath, taxonomyPath];
    },

    async loadContent() {
      const schema = JSON.parse(fs.readFileSync(schemaPath, 'utf8'));
      const taxonomy = yaml.load(fs.readFileSync(taxonomyPath, 'utf8')) as Taxonomy;
      const validate = new Ajv({allErrors: true}).compile(schema);
      fs.rmSync(staticOut, {recursive: true, force: true});

      const accelerators: Accelerator[] = [];
      const dirs = fs
        .readdirSync(accDir, {withFileTypes: true})
        .filter((d) => d.isDirectory() && fs.existsSync(path.join(accDir, d.name, 'accelerator.yaml')));

      for (const d of dirs) {
        const dir = path.join(accDir, d.name);
        const file = path.relative(repoRoot, path.join(dir, 'accelerator.yaml'));
        const raw = yaml.load(fs.readFileSync(path.join(dir, 'accelerator.yaml'), 'utf8'), {
          schema: yaml.JSON_SCHEMA, // keep `updated` as a string, not a Date
        }) as Accelerator;

        if (!validate(raw)) {
          const errs = validate.errors!.map((e) => `${e.instancePath || '/'} ${e.message}`).join('; ');
          fail(file, errs);
        }
        if (raw.id !== d.name) fail(file, `id "${raw.id}" must equal folder name "${d.name}"`);

        for (const [field, key] of Object.entries(FACETS)) {
          const value = (raw as any)[field];
          if (value === undefined) continue;
          const allowed = new Set((taxonomy[key] ?? []).map((t) => t.id));
          for (const v of [].concat(value)) {
            if (!allowed.has(v)) fail(file, `${field}: unknown value "${v}" (add it to schema/taxonomy.yaml)`);
          }
        }

        const publicBase = `${context.baseUrl}accelerators/${raw.id}`.replace(/\/+/g, '/');
        const destDir = path.join(staticOut, raw.id);
        const publishAsset = (field: string, rel: string) => {
          const asset = path.resolve(dir, rel);
          if (!asset.startsWith(`${dir}${path.sep}`) || !fs.statSync(asset, {throwIfNoEntry: false})?.isFile() ||
              !fs.realpathSync(asset).startsWith(`${fs.realpathSync(dir)}${path.sep}`)) {
            fail(file, `${field}: expected a file within the accelerator folder: "${rel}"`);
          }
          return copyAsset(dir, path.relative(dir, asset), destDir, publicBase);
        };
        for (const key of ['diagram', 'diagramDark', 'screenshot'] as const) {
          const rel = raw[key];
          if (rel) raw[key] = publishAsset(key, rel);
        }
        raw.demoClips = raw.demoClips?.map((clip, index) => ({
          ...clip,
          image: publishAsset(`demoClips[${index}].image`, clip.image),
        }));

        const relPath = raw.path ?? `accelerators/${raw.id}`;
        const codeUrl = raw.repo ?? `${options.repoUrl}/tree/${branch}/${relPath}`;
        const readmePath = path.join(dir, 'README.md');
        if (raw.status === 'available' && !raw.repo && !fs.existsSync(readmePath)) {
          fail(file, 'available accelerators need a README.md');
        }
        if (raw.deploy?.guide) {
          const guide = path.resolve(dir, raw.deploy.guide);
          if (raw.repo || !guide.startsWith(`${dir}${path.sep}`) || !fs.statSync(guide, {throwIfNoEntry: false})?.isFile()) {
            fail(file, 'deploy.guide must point to a local deployment guide in this accelerator folder');
          }
          raw.deploy.guide = `${options.repoUrl}/blob/${branch}/${relPath}/${raw.deploy.guide}`;
        }

        accelerators.push({...raw, codeUrl, permalink: `/accelerators/${raw.id}`});
      }

      // Featured first, then available before coming soon, then most recently updated.
      accelerators.sort(
        (a, b) =>
          Number(!!b.featured) - Number(!!a.featured) ||
          Number(b.status === 'available') - Number(a.status === 'available') ||
          (b.updated ?? '').localeCompare(a.updated ?? '') ||
          a.title.localeCompare(b.title),
      );

      return {accelerators, taxonomy, repoUrl: options.repoUrl};
    },

    async contentLoaded({content: catalog, actions}) {
      actions.setGlobalData(catalog);
      for (const acc of catalog.accelerators) {
        if (acc.status !== 'available') continue;
        const entry = await actions.createData(
          `accelerator-${acc.id}.json`,
          JSON.stringify({accelerator: acc}),
        );
        actions.addRoute({
          path: `${context.baseUrl}accelerators/${acc.id}`.replace(/\/+/g, '/'),
          component: '@site/src/components/AcceleratorDetail',
          modules: {data: entry},
          exact: true,
        });
      }
    },
  };
}
