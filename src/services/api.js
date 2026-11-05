import axios from 'axios';

const api = axios.create({
  baseURL: 'http://10.135.60.62:3000/', // Substitua pelo IP Local
});

export default api;