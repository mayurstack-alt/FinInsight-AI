export function message(e) {
  return requestMessage(e.response?.status, e.response?.data)
}
export function requestMessage(status, data) {
  if (!status)
    return 'Connection interrupted. Check My reports before resubmitting.'
  if (status === 429) return 'Too many requests. Wait before trying again.'
  if (status === 404) return 'This report or file is no longer available.'
  if (status === 401) return 'Your session expired. Please sign in again.'
  if (status === 403) return 'You don’t have access to this report.'
  if (status === 422 && Array.isArray(data?.errors)) {
    const messages = data.errors
      .map((x) => x?.message)
      .filter((x) => typeof x === 'string' && x.trim())
    if (messages.length) return messages.join(' ')
  }
  if (status === 422 && !data?.detail)
    return 'Check the submitted fields and try again.'
  return typeof data?.detail === 'string' && status < 500
    ? data.detail
    : 'The service is temporarily unavailable. Please try again.'
}
