/**
 * An abbreviation that ends with a period, as in "e.g." or "vs.". A period after one does not
 * end a sentence, so "e.g. Lodash" or "e.g. @ada for the mock?" stays in its sentence.
 */
export const ABBREVIATION_END = /(\b[a-z]\.[a-z]\.|\b(?:etc|vs|cf|approx)\.)$/i;
