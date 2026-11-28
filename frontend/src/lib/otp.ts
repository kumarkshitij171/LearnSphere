// The dev bypass code (backend/utils/devMode.ts) is six digits too, so the form needs no exception.
export const isSubmittableOtp = (code: string) => /^\d{6}$/.test(code);
