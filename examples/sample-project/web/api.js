export const api = {
  get(url) {
    return request('GET', url)
  },
  post: async (url, body) => {
    return request('POST', url, body)
  }
}
function request(method, url, body) {
  return fetch(url, { method, body: JSON.stringify(body) })
}
class HttpClient {}
class BaseStore {}
