import {themes as prismThemes} from 'prism-react-renderer';
import type {Config} from '@docusaurus/types';
import type * as Preset from '@docusaurus/preset-classic';

const org = 'microsoft-foundry';
const repo = 'foundry-agent-accelerators';
const repoUrl = `https://github.com/${org}/${repo}`;
const pagesUrl = new URL(process.env.PAGES_BASE_URL || `https://${org}.github.io/${repo}/`);

const config: Config = {
  title: 'Foundry Agent Accelerators',
  tagline: 'Deployable reference implementations for agents on Microsoft Foundry',
  favicon: 'img/foundry-logo.png',
  url: pagesUrl.origin,
  baseUrl: `${pagesUrl.pathname.replace(/\/+$/, '')}/`,
  organizationName: org,
  projectName: repo,
  trailingSlash: false,
  onBrokenLinks: 'throw',
  i18n: {defaultLocale: 'en', locales: ['en']},

  presets: [
    [
      'classic',
      {
        docs: false,
        blog: false,
        theme: {customCss: './src/css/custom.css'},
      } satisfies Preset.Options,
    ],
  ],

  plugins: [['./plugins/accelerators/index.ts', {repoUrl}]],

  themeConfig: {
    colorMode: {respectPrefersColorScheme: true},
    navbar: {
      title: 'Foundry Agent Accelerators',
      logo: {alt: 'Microsoft Foundry', src: 'img/foundry-logo.png'},
      items: [
        {href: repoUrl, label: 'GitHub', position: 'right'},
      ],
    },
    footer: {
      style: 'dark',
      copyright: `Samples are provided as-is under the MIT License and are not officially supported Microsoft products.`,
    },
    prism: {theme: prismThemes.github, darkTheme: prismThemes.dracula},
  } satisfies Preset.ThemeConfig,
};

export default config;
