export function validAvatar(value) {
  if (!value) return true
  if (
    value.length > 2048 ||
    !/^https?:\/\/[^/?#]/i.test(value) ||
    /[\s\\]/.test(value)
  )
    return false
  try {
    const url = new URL(value)
    return (
      (url.protocol === 'https:' ||
        (import.meta.env?.DEV && url.protocol === 'http:')) &&
      !url.username &&
      !url.password
    )
  } catch {
    return false
  }
}
export function changes(user, name, url) {
  const patch = {}
  if ((user.full_name ?? '') !== name.trim()) patch.full_name = name.trim()
  if ((user.avatar_url ?? '') !== url.trim()) patch.avatar_url = url.trim()
  return patch
}
