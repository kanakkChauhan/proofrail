export const APP_TITLE = "Proofrail";

export function formatPageTitle(section?: string): string {
  if (!section || section.trim().length === 0) {
    return APP_TITLE;
  }
  return `${section.trim()} | ${APP_TITLE}`;
}
