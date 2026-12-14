/** A driver's name or class in one form: "ThorlabsElliptec", "thorlabs_elliptec" and "Thorlabs Elliptec" are all "thorlabs_elliptec". */
export const driverKey = (name: string) =>
	name.replace(/([a-z0-9])([A-Z])/g, '$1_$2').replace(/([A-Z]+)([A-Z][a-z])/g, '$1_$2').toLowerCase().replace(/[^a-z0-9]+/g, '_').replace(/^_|_$/g, '');

/** Whether a device runs one of the drivers a widget names (`meta.driver`): matched by the device's class, which is the driver's name in PascalCase. */
export const runsDriver = (info: { schema?: { class?: string } | null }, driver: string | string[]) => {
	const key = driverKey(info.schema?.class ?? '');
	return key !== '' && (Array.isArray(driver) ? driver : [driver]).some((d) => driverKey(d) === key);
};
