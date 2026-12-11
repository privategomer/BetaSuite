export interface HelpLocation {
  readonly page: string;
  readonly anchor?: string;
}

export interface HelpRequest {
  readonly topic: string;
  readonly legacyAnchor?: string;
}

export type OpenHelp = ( topic: string, legacyAnchor?: string ) => void;

export const HELP_HOME = 'docs/README.md';
