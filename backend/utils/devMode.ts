// Local-development conveniences. Strictly NODE_ENV === 'development': production, test and an
// unset NODE_ENV never qualify, so none of this can switch on by accident.
export const DEV_BYPASS_OTP = '526829';

export const isDevMode = () => process.env.NODE_ENV === 'development';

export const isDevBypassOtp = (otp: unknown) => isDevMode() && otp === DEV_BYPASS_OTP;
