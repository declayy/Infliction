export async function fitAvatarToReferences({
  images,
  loaded,
  estimateShape,
  generate,
  fitGeometry,
  fitSkinTone,
}) {
  if (!Array.isArray(images) || images.length < 1 || images.length > 8) {
    throw new Error("Für den Referenzabgleich werden 1–8 Bilder benötigt.");
  }

  const result = {
    generated: false,
    geometryApplied: false,
    skinToneApplied: false,
    warnings: [],
  };

  if (!loaded) {
    const shape = await estimateShape(images);
    if (!shape) {
      throw new Error("Gesicht oder Oberkörper muss frontal und ausreichend groß sichtbar sein.");
    }
    await generate(shape);
    result.generated = true;
  }

  for (const [field, operation, label] of [
    ["geometryApplied", fitGeometry, "Körper- und Gesichtsform"],
    ["skinToneApplied", fitSkinTone, "Hautfarbe"],
  ]) {
    try {
      result[field] = typeof operation === "function" && !!(await operation(images));
    } catch (error) {
      result.warnings.push(`${label}: ${String(error?.message || error)}`);
    }
    if (!result[field] && !result.warnings.some(warning => warning.startsWith(`${label}:`))) {
      result.warnings.push(`${label}: anhand der sichtbaren Referenz nicht messbar oder vom Avatar nicht unterstützt`);
    }
  }

  if (!result.generated && !result.geometryApplied && !result.skinToneApplied) {
    throw new Error(`Der Avatar blieb unverändert. ${result.warnings.join(". ")}`);
  }
  return result;
}
