"""Fit of the blend rule's three coefficients on all of DISCOVERY (rows with 180 s or more left). Output is copied into the amendment as fixed numbers."""
import numpy as np, json
from sklearn.linear_model import LogisticRegression
from lib import *
from rules import lg
D = load('DISCOVERY'); sig, z, pc = law_apply(D); ok = np.isfinite(pc) & (D['tau'] >= 180)
X = np.c_[lg(D['mid'][ok]), lg(pc[ok])]; m = LogisticRegression(C=10.0, max_iter=5000).fit(X, D['Y'][ok])
c = [round(float(m.intercept_[0]), 4), round(float(m.coef_[0][0]), 4), round(float(m.coef_[0][1]), 4)]; print('rows', int(ok.sum()), 'coefficients [c0, c_mid, c_law] =', c)
# slot-clustered standard errors of the coefficients (sandwich)
p = m.predict_proba(X)[:, 1]; Z = np.c_[np.ones(len(p)), X]; H = (Z * (p * (1 - p))[:, None]).T @ Z; u, inv = np.unique(D['slot'][ok], return_inverse=True)
S = np.zeros((len(u), 3)); np.add.at(S, inv, Z * (D['Y'][ok] - p)[:, None]); V = np.linalg.inv(H) @ (S.T @ S) @ np.linalg.inv(H); print('clustered t:', (np.r_[m.intercept_, m.coef_[0]] / np.sqrt(np.diag(V))).round(2), ' t of c_mid against 1:', round(float((m.coef_[0][0] - 1) / np.sqrt(V[1, 1])), 2))
