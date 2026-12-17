import React from 'react';
import {useColorMode} from '@docusaurus/theme-common';
import {FluentProvider, SSRProvider, webDarkTheme, webLightTheme} from '@fluentui/react-components';

// Fluent v9 needs a provider below Docusaurus's color mode context, so each page wraps its body in this.
export default function FluentShell({children}: {children: React.ReactNode}) {
  const {colorMode} = useColorMode();
  return (
    <SSRProvider>
      <FluentProvider
        theme={colorMode === 'dark' ? webDarkTheme : webLightTheme}
        style={{background: 'transparent', color: 'inherit'}}>
        {children}
      </FluentProvider>
    </SSRProvider>
  );
}
