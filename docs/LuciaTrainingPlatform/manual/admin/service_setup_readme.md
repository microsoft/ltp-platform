## 0. Before you begin

You need to create all required resources in your cloud provider.  

0. Prepare a resource group. If there is no, create a resource group in your cloud provider. 
    * For example, in Azure, you can create a resource group by:
    ```bash
    az group create --name <rg_name> --location <location>
    ```
    1. You may need to provide a ssh key in this resource group. You can create one in portal or  {#ssh_key}
    ```bash
    ssh-keygen -t rsa -b 4096 -C "<your_email>" -f ~/.ssh/id_rsa
    az sshkey create --location <location> --resource-group <rg_name> --name <ssh_key_name> --public-key @~/.ssh/id_rsa.pub
    ```
    or Create a new SSH public key resource with auto-generated value.
    ```bash
    az sshkey create --location <location> --resource-group <rg_name> --name <ssh_key_name>  
    ```

    

1. Configure required parameters in `contrib/aks/aks.bicepparam` file, and deploy an aks cluster and related resources by using `contrib/aks/aks.bicep`. 

    ```bash
    az deployment group create --resource-group <rg_name> --template-file contrib/aks/aks.bicep --parameters @contrib/aks/aks.bicepparam
    ```

    For native MI+FIC login, use the following command instead. It deploys the
    Bicep parameter file and assigns an **existing shared UAMI** only to VMSSes
    belonging to User node pools labeled `pai-master=true`, preserving existing
    identities. It rejects pools also labeled `pai-worker=true`.
    Run with Python 3 and an authenticated Azure CLI that supports Bicep parameter
    files. Select the target subscription with `az account set` first.

    ```bash
    python3 contrib/aks/scripts/ensure-service-identity.py \
      --resource-group <rg_name> \
      --identity-resource-id <existing_uami_resource_id> \
      --deploy-parameters contrib/aks/aks.bicepparam
    ```

    The operator needs deployment permissions, VMSS identity write access in the
    AKS node resource group, and permission to assign the shared UAMI (for example,
    Managed Identity Operator on that identity). The script does not create the MI,
    grant RBAC roles, or configure the application's FIC. Configure MI+FIC login as
    described in [the authentication guide](../../../manual/cluster-admin/how-to-manage-users-and-groups.md#aks-managed-identity-authentication).
    Do not assign the login identity to the external training worker VMSS.

    For an existing cluster, omit `--deploy-parameters`. After every service pool
    replacement or upgrade, run the same command with `--check-only` to detect a
    missing binding; omit `--check-only` to restore it. This is an operator-run
    lifecycle step, not an automatic upgrade hook. The template enables automatic
    patch upgrades, so creation-time automation alone does not guarantee persistence
    or availability. Direct AKS VMSS changes retain their AKS support limitations;
    confirm support and an upgrade validation process before production rollout.
    The check verifies the VMSS model, not per-instance IMDS availability.
    Validate native MI token acquisition and login on every REST Server node;
    the script never reimages or restarts nodes.

    * To avoid SFI items, you may need to set a NSG to the storage account. You can do this manually in the portal.

2. Configure required parameters in `contrib/aks/vmss.bicepparam` file, and deploy a vmss and related resources by using `contrib/aks/vmss.bicep`.
    
    ```bash
    az deployment group create --resource-group <rg_name> --template-file contrib/aks/vmss.bicep --parameters @contrib/aks/vmss.bicepparam
    ```

    * This step assumes there is a ssh key in your provided resource group. If you don't have a ssh key, you need to [create one](#ssh_key) in the resource group.
    * If the value of `vmssSku` in `vmss.bicepparam` does not exist in `contrib/aks/provisionscript.bicep`, you need to add it in `contrib/aks/provisionscript.bicep` file.

    * If you already have a vmss created in other way, you need to update it by deploying `contrib/aks/vmss-upgrade.bicep` file.  

    * Even the `System assigned identity` be claimed as `enable`, it might be not enabled in this vmss. You can enable it manually in the portal. 

3. Ensure your account are the "Azure Kubernetes Service RBAC Cluster Admin" of the `aks-openpai` AKS cluster. This role can be added during step 1. 

4. Ensure your account has the owner role of the `luciaopenai` acr which hosts the docker images of pai services. 


## 1. Setup the aks cluster

1. Setup a dev box and login by:
    ```bash
    az login --use-device-code
    az account set --subscription <your-subscription-id>
    az aks get-credentials --resource-group <rg_name> --name aks-openpai --overwrite-existing # --context <your_context_name> # set a context name if you have multiple aks clusters
    kubelogin convert-kubeconfig -l azurecli
    # kubectl config get-contexts # show all contexts
    # kubectl config use-context <your_context_name> # switch context 

    ```
2. Attach the `luciaopenai` acr to the `aks-openpai` cluster by:
    ```bash
    az aks update --name aks-openpai --resource-group <rg_name> --attach-acr  /subscriptions/c8d60900-6fe3-4e3c-a626-63616f03478f/resourceGroups/openpai/providers/Microsoft.ContainerRegistry/registries/luciaopenai
    ```

3. Configure a `contrib/kubespray/aks-pv.yaml` by referencing the `contrib/kubespray/aks-pv.yaml.template` file. These values should be aligned with the values in `contrib/aks/aks.bicepparam`.

   These bootstrap steps provision new `ltp` resources. They do not move existing `default` claims or rebind PVs. For an existing cluster, see `tools/migrateLtpNamespace.txt` before provisioning. Reuse the existing managed identities and keep the old federated credentials until the cutover is verified. The ACR and AzCopy subjects are `system:serviceaccount:ltp:azure-acr-identity` and `system:serviceaccount:ltp:blob-access-pod-sa`. Kubelet image pulls still use the node identity.

4. Run :
    ```bash
    bash contrib/kubespray/script/setup_k8s.sh
    ```

5. Run
   ```bash
   bash contrib/kubespray/script/setup_storage_identity.sh <resourceGroup> <storageIndentityName>
   ```
   where `resourceGroup` is the resource group name which the AKS and the managed identity locates in, and `storageIdentityName` is the name of the managed identity which has been assigned the role of "Storage Blob Data Contributer" and "Storage Blob Data Reader" for the storage account where blob locates in.

6. Configure three yaml files in <your_config_folder>:
    * config.yaml
    * layout.yaml
    * services-configuration.yaml
    
    These files are used to configure the services in the cluster. You can get them from existing openpai cluster by:
    ```bash
    ./paictl.py config pull -o <config_folder>
    ```
    And then modify them according to your needs.

7. Run the following command to deploy the services:
    ```bash
    bash contrib/kubespray/script/start-service-in-dev-box.all.sh -c <your_config_folder> -n <your_cluster_name>
    ```

8. Setup the a domain name for the aks cluster.
    8.1 Get the public ip of pylon service by:
    ```bash
    kubectl get svc 
    ```
    8.2 Create a domain name and point it to the public ip of pylon service.

    8.3 Add the new domain name into `openpai-cluster` Application Registration in Azure AD.
        * Make sure you are the owner of the `openpai-cluster` Application Registration.
        * Go to Azure portal -> Microsoft Entra iD -> App registrations -> openpai-cluster -> Authentication -> Add a platform -> Web -> Redirect URIs
